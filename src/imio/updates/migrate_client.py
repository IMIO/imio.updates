# -*- coding: utf-8 -*-
"""Migrates in place an iA.Docs client from its `_docs_30` buildout to its `_docs_31` one (DMS-1249).

Launched during the day with `nohup setsid`, it announces the slot, copies the data ahead, waits for T0, then stops
3.0, copies what changed, migrates and reopens on 3.1. Run again, it resumes after its last finished step.
"""
from datetime import datetime
from imio.pyutils.system import post_request
from imio.updates.update_instances import get_instance_port
from imio.updates.update_instances import search_in_port_cfg

import argparse
import glob
import json
import os
import re
import requests
import signal
import subprocess
import sys
import time


BASEDIR = "/srv/instances"
OLD, NEW = "_docs_30", "_docs_31"
PUPPET = ["sudo", "/opt/puppetlabs/puppet/bin/puppet", "agent", "-t"]
SUPERVISOR_CONF = "/etc/supervisor"
SOLR_PARTS = "axy"
SOLR_CATALOG_ONLY = "__catalog_only__"  # an index no query uses: every search goes to the catalog
STEPS = ("announce", "lock_new", "copy_ahead", "wait", "stop_old", "copy", "migrate", "reopen", "solr_sync")
T0_STEP = "stop_old"  # from this step on, the site is closed
DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
          "novembre", "décembre")


class Failure(Exception):
    """The migration can't go on."""


def log(msg):
    print("{:%Y-%m-%d %H:%M:%S} {}".format(datetime.now(), msg), flush=True)


def read(path):
    with open(path) as stream:
        return stream.read()


def fr_date(when):
    """'vendredi 24 octobre à 20 h'"""
    minutes = " {:02d}".format(when.minute) if when.minute else ""
    return "{} {} {} à {} h{}".format(DAYS[when.weekday()], when.day, MONTHS[when.month - 1], when.hour, minutes)


def upgrade_destination(path):
    """Destination of the 3.0 -> 3.1 upgrade step: update_instances only runs the step with this destination."""
    zcml = read(os.path.join(path, "parts/omelette/imio/dms/mail/migrations/upgrades.zcml"))
    match = re.search(r'destination="([^"]+)"[^>]*handler="imio\.dms\.mail\.migrations\.migrate_to_3_1\.migrate"', zcml)
    if not match:
        raise Failure("No 3.0 -> 3.1 upgrade step in {}".format(path))
    return match.group(1)


def migration_parts(path, solr):
    """FUNC_PART letters of the 3.0 -> 3.1 migration, in running order. Without Solr, no a, x, y."""
    code = read(os.path.join(path, "parts/omelette/imio/dms/mail/migrations/migrate_to_3_1.py"))
    parts = sorted(set(re.findall(r'is_in_part\("(\w)"\)', code)))  # a, b, c... t, x, y: alphabetical is running
    return [part for part in parts if solr or part not in SOLR_PARTS]


class Migration:
    def __init__(self, client, at, deadline, doit=False):
        self.client, self.at, self.deadline, self.doit = client, at, deadline, doit
        self.old, self.new = client + OLD, client + NEW
        self.old_path, self.new_path = os.path.join(BASEDIR, self.old), os.path.join(BASEDIR, self.new)
        self.state_path = os.path.join(self.new_path, "migrate_client.json")
        self.state = {"done": [], "parts": [], "running": [], "warnings": [], "reopened": ""}
        if os.path.exists(self.state_path):
            self.state.update(json.loads(read(self.state_path)))
        self.slot = "du {} au {}".format(fr_date(at), fr_date(deadline))

    def save(self):
        with open(self.state_path + ".tmp", "w") as stream:  # a killed run leaves the previous state readable
            json.dump(self.state, stream)
        os.replace(self.state_path + ".tmp", self.state_path)

    def inspect(self):
        """Checks the buildouts and derives what the migration needs."""
        if not os.path.exists(os.path.join(self.new_path, "bin/instance-debug")):
            raise Failure("{} isn't built".format(self.new_path))
        copy_data = os.path.join(self.new_path, "copy-data.sh")
        source = read(copy_data)
        if 'SOURCE_HOST="localhost"' not in source or 'SOURCE_PATH="{}"'.format(self.old_path) not in source:
            raise Failure("{} doesn't copy from {} on this VM".format(copy_data, self.old_path))
        self.solr = bool(re.search(r"^\s+solr\.cfg$", read(os.path.join(self.new_path, "buildout.cfg")), re.M))
        self.destination = upgrade_destination(self.new_path)
        self.parts = migration_parts(self.new_path, self.solr)
        self.plone = search_in_port_cfg(self.new_path, "plone-path")
        self.port = get_instance_port(self.new_path)

    # helpers

    def run(self, *cmd, **kwargs):
        log("=> {}".format(" ".join(cmd)))
        return subprocess.run(cmd, text=True, errors="replace", capture_output=True, **kwargs)

    def update_instances(self, bldt, *args, timeout=None):
        """Runs update_instances on one buildout. Its errors are '!!' lines: it always exits with 0."""
        bindir = os.path.dirname(os.path.abspath(sys.argv[0]))
        cmd = [os.path.join(bindir, "update_instances"), "-p", "^{}$".format(bldt), "-d"]
        log("=> {}".format(" ".join(cmd + list(args))))
        # own session, to kill the instance it runs as well
        proc = subprocess.Popen(cmd + list(args), text=True, errors="replace", stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate()
            raise Failure("deadline reached during '{}'".format(" ".join(args)))
        errors = [line for line in err.splitlines() if line.startswith("!!")]
        if proc.returncode or errors:
            raise Failure("update_instances {}: {}".format(" ".join(args), " ".join(errors) or proc.returncode))
        if "Buildout {}/{}".format(BASEDIR, bldt) not in out:  # skipped silently when its zeoserver is stopped
            raise Failure("update_instances didn't find {}".format(bldt))
        return out

    def programs(self, bldt, status=None):
        """Supervisor programs of the buildout (instance1, worker-amqp...), only those in status if given."""
        out = self.run("supervisorctl", "status")
        if out.returncode not in (0, 3):  # 3 when a program isn't running
            raise Failure("supervisorctl status: {}".format(out.stdout + out.stderr))
        prefix = bldt + "-"
        return sorted(line.split()[0][len(prefix):] for line in out.stdout.splitlines()
                      if line.startswith(prefix) and (status is None or line.split()[1] == status))

    def supervisor(self, command, bldt, programs):
        if programs:
            self.run("supervisorctl", command, *["{}-{}".format(bldt, program) for program in programs])

    def puppet(self):
        for _ in range(30):
            out = self.run(*PUPPET)  # exit code 2 when changes were applied, failures elsewhere aren't ours
            if "already in progress" not in out.stdout + out.stderr:
                return
            time.sleep(60)
        raise Failure("Puppet stayed busy for 30 minutes")

    def lock(self, bldt):
        """The maintenance lock makes Puppet write the programs with autostart=false: stopped, even at reboot."""
        open(os.path.join(BASEDIR, bldt, ".maintenance"), "a").close()
        self.puppet()
        self.supervisor("stop", bldt, self.programs(bldt))  # also when Puppet didn't apply the lock
        files = glob.glob(os.path.join(SUPERVISOR_CONF, "{}-*.ini".format(bldt)))
        if not files or any(re.search(r"^autostart=true$", read(path), re.M) for path in files):
            raise Failure("Puppet didn't apply the lock of {}".format(bldt))
        running = self.programs(bldt, "RUNNING")
        if running:
            raise Failure("{} still running: {}".format(bldt, ", ".join(running)))

    def banner(self, bldt, delete, add=None):
        args = []
        for msg_id in delete:
            args += ["-w", 'id="{}" delete=True'.format(msg_id)]
        if add:
            msg_id, text, end = add
            args += ["-w", 'id="{}" text="{}" activate=True end="{:%Y%m%d-%H%M}"'.format(msg_id, text, end)]
        self.update_instances(bldt, *args)

    def copy_data(self, *args):
        out = self.run("./copy-data.sh", "quiet", *args, cwd=self.new_path)
        if out.returncode:
            raise Failure("copy-data.sh failed: see {}/copy-data.log".format(self.new_path))

    def migrate_part(self, part, timeout=None):
        return self.update_instances(self.new, "-z", "-f", "upgrade", "imio.dms.mail:default", self.destination,
                                     "-v", "FUNC_PARTS=" + part, "-v", "BATCHING=fy", "-v", "BATCH=5000",
                                     timeout=timeout)

    # steps

    def announce(self):
        text = "Mise à jour d’iA·Docs : l’application sera indisponible {}.".format(self.slot)
        self.banner(self.old, ["maintenance-failed"], ("maintenance-planned", text, self.deadline))

    def lock_new(self):
        self.lock(self.new)

    def copy_ahead(self):
        try:
            self.copy_data()
        except Failure as failure:  # the copy at T0 copies everything anyway
            self.warn("copy ahead: {}".format(failure))

    def wait(self):
        while datetime.now() < self.at:
            time.sleep(max(0, min(60, (self.at - datetime.now()).total_seconds())))

    def stop_old(self):
        if not self.state["running"]:  # a resumed run finds 3.0 already stopped
            self.state["running"] = self.programs(self.old, "RUNNING")
            self.save()
        self.lock(self.old)

    def copy(self):
        self.copy_data("--remove-email-dms")  # also stops the mail service of 3.0

    def migrate(self):
        self.supervisor("start", self.new, ["zeoserver"])
        for part in self.parts:
            if part == "y" or part in self.state["parts"]:  # the Solr sync runs after reopening
                continue
            timeout = (self.deadline - datetime.now()).total_seconds()
            if timeout <= 0:
                raise Failure("deadline reached before part {}".format(part))
            make_log = os.path.join(self.new_path, "make.log")
            size = os.path.getsize(make_log) if os.path.exists(make_log) else 0
            self.migrate_part(part, timeout)
            with open(make_log) as stream:
                stream.seek(size)
                if "REPLACEMENTS IN POD TEMPLATES" in stream.read().replace("No replacement was done.", ""):
                    self.warn("templates changed by the expressions cleaning: see make.log")
            self.state["parts"].append(part)
            self.save()
        if self.solr:
            self.update_instances(self.new, "-f", "solr_required", SOLR_CATALOG_ONLY)

    def reopen(self):
        self.supervisor("start", self.new, ["zeoserver"])  # stopped if the runner was restarted
        self.banner(self.new, ["maintenance-planned"])  # copied from 3.0
        if os.path.exists(os.path.join(self.new_path, ".maintenance")):  # resumed after removing it
            os.remove(os.path.join(self.new_path, ".maintenance"))
        while True:  # Puppet starts the programs once the switch MR is published
            self.puppet()
            missing = set(self.state["running"]) - set(self.programs(self.new, "RUNNING"))
            if not missing:
                break
            if datetime.now() > self.deadline:
                raise Failure("not started on 3.1 (is the switch MR merged?): {}".format(", ".join(sorted(missing))))
            time.sleep(300)
        url = "http://localhost:{}/{}/ok".format(self.port, self.plone)
        for _ in range(30):
            try:
                if requests.get(url, timeout=30).status_code == 200:
                    self.state["reopened"] = "{:%Y-%m-%d %H:%M}".format(datetime.now())
                    return
            except requests.RequestException:
                pass
            time.sleep(10)
        raise Failure("{} doesn't answer".format(url))

    def solr_sync(self):
        if self.solr:
            self.migrate_part("y")
            self.update_instances(self.new, "-f", "solr_required", "SearchableText")

    # run

    def warn(self, msg):
        log("WARNING: {}".format(msg))
        self.state["warnings"].append(msg)
        self.save()

    def failed(self, step, failure):
        """Before T0, 3.0 is still live. After, 3.1 is stopped and locked and 3.0 tells why it stays closed."""
        msg = "{}: failed at {}: {}".format(self.client, step, failure)
        log(msg)
        if STEPS.index(step) < STEPS.index(T0_STEP):
            return msg + ". Still on 3.0: take it out of the switch MR before T0."
        if step == "solr_sync":
            return msg + ". Open on 3.1, searches on the catalog: rerun the Solr sync."
        for action in (lambda: self.lock(self.new), self.failure_banner):  # each one even if the other fails
            try:
                action()
            except Exception as exc:  # report the original failure anyway
                msg += " (and while closing: {})".format(exc)
        return msg + ". Closed: roll back with `docs31-mrs.py rollback {}`.".format(self.client)

    def failure_banner(self):
        """Shown on 3.0 once the rollback reopens it."""
        text = ("La mise à jour d’iA·Docs prévue {} n’a pas pu aboutir. L’application reste disponible dans sa "
                "version actuelle ; la mise à jour sera reprogrammée.".format(self.slot))
        self.supervisor("start", self.old, ["zeoserver"])
        try:
            self.banner(self.old, ["maintenance-planned"],
                        ("maintenance-failed", text, self.deadline.replace(hour=23, minute=59)))
        finally:
            self.supervisor("stop", self.old, ["zeoserver"])

    def describe(self):
        log("{} -> {}, {} (Solr: {})".format(self.old, self.new, self.slot, self.solr and "yes" or "no"))
        log("upgrade imio.dms.mail:default {}, parts {}".format(self.destination, "".join(self.parts)))
        log("running on 3.0: {}".format(", ".join(self.programs(self.old, "RUNNING"))))
        log("done: {}".format(", ".join(self.state["done"]) or "nothing"))

    def __call__(self):
        try:
            self.inspect()
            self.describe()
        except (Failure, OSError) as failure:
            return "{}: {}".format(self.client, failure)
        if not self.state["done"] and self.at < datetime.now():  # would stop a live site right away
            return "{}: T0 {:%Y-%m-%d %H:%M} is past".format(self.client, self.at)
        if not self.doit:
            log("Dry run: use -d to run {}".format(", ".join(s for s in STEPS if s not in self.state["done"])))
            return None
        for step in STEPS:
            if step in self.state["done"]:
                continue
            log("STEP {}".format(step))
            try:
                getattr(self, step)()
                self.state["done"].append(step)
                self.save()
            except Exception as exc:
                return self.failed(step, exc)
        warnings = self.state["warnings"] and " Warnings: {}.".format("; ".join(self.state["warnings"])) or ""
        return "{}: migrated to 3.1, reopened at {}.{}".format(self.client, self.state["reopened"], warnings)


def main():
    def when(value):
        return datetime.strptime(value, "%Y-%m-%d %H:%M")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", help="buildout prefix, as in CLIENT_docs_30")
    parser.add_argument("--at", required=True, type=when, help="T0, local time: '2026-12-04 20:00'")
    parser.add_argument("--deadline", required=True, type=when, help="reopened by, local time: '2026-12-07 07:00'")
    parser.add_argument("-d", "--doit", action="store_true", help="apply (dry run otherwise)")
    parser.add_argument("-post", "--post", help="Mattermost hook to post the result to")
    ns = parser.parse_args()
    result = Migration(ns.client, ns.at, ns.deadline, ns.doit)()
    if result:
        log(result)
        if ns.post and ns.doit:
            hook = ns.post if ns.post.startswith("http") else "https://chat.imio.be/hooks/{}".format(ns.post)
            post_request(hook, json={"text": result})
