# -*- coding: utf-8 -*-
#
# tests
# IMIO <support@imio.be>
#
from datetime import datetime
from imio.updates.migrate_client import Failure
from imio.updates.migrate_client import Migration
from imio.updates.migrate_client import migration_parts
from imio.updates.migrate_client import STEPS
from imio.updates.migrate_client import upgrade_destination
from imio.updates.update_instances import check_buildout
from imio.updates.update_instances import run_function_parts
from unittest.mock import patch

import os
import subprocess
import tempfile
import unittest


class TestUpdateInstances(unittest.TestCase):
    """ """

    @patch("imio.updates.update_instances.run_function")
    @patch("imio.updates.update_instances.doit", True)
    @patch("imio.updates.update_instances.get_instance_home", return_value="")
    @patch("imio.updates.update_instances.get_batch_config")
    def test_run_function_parts(self, mock_get_batch_config, mock_get_instance_home, mock_run_function):
        """ """
        call_res = []
        params = {}
        batch_config = {}

        def reset(c_r, prs):
            c_r.clear()
            prs["env"] = ""

        def mock_run_function_se(*args, **kwargs):
            call_res.append(kwargs)
            return 0  # Simulate successful execution

        mock_run_function.side_effect = mock_run_function_se

        # BATCH TOTALS
        # ll < bn
        reset(call_res, params)
        params["env"] = "SPACEX=GREAT"
        run_function_parts("a", {"batch": 10, "a": 5}, params)
        self.assertEqual(len(call_res), 1)
        self.assertEqual(call_res[0]["run_nb"], 1)
        self.assertEqual(call_res[0]["env"], "SPACEX=GREAT FUNC_PART=a BATCH=10 IU_RUN1=1")
        # ll = bn
        reset(call_res, params)
        run_function_parts("a", {"batch": 10, "a": 10}, params)
        self.assertEqual(len(call_res), 1)
        self.assertEqual(call_res[0]["run_nb"], 1)
        self.assertEqual(call_res[0]["env"], "FUNC_PART=a BATCH=10 IU_RUN1=1")
        # ll > bn and exact multiple
        reset(call_res, params)
        run_function_parts("a", {"batch": 10, "a": 20}, params)
        self.assertEqual(len(call_res), 2)
        self.assertListEqual([dic["run_nb"] for dic in call_res], [1, 2])
        self.assertListEqual(
            [dic["env"] for dic in call_res], ["FUNC_PART=a BATCH=10 IU_RUN1=1", "FUNC_PART=a BATCH=10 BATCH_LAST=1"]
        )
        # ll > bn and not multiple
        reset(call_res, params)
        run_function_parts("a", {"batch": 10, "a": 22}, params)
        self.assertEqual(len(call_res), 3)
        self.assertListEqual([dic["run_nb"] for dic in call_res], [1, 2, 3])
        self.assertListEqual(
            [dic["env"] for dic in call_res],
            ["FUNC_PART=a BATCH=10 IU_RUN1=1", "FUNC_PART=a BATCH=10", "FUNC_PART=a BATCH=10 BATCH_LAST=1"],
        )

        def mock_get_batch_config_se(var):
            return batch_config

        mock_get_batch_config.side_effect = mock_get_batch_config_se

        # BATCHING
        params["bldt"] = "xx"
        params["buildouts"] = {"xx": {"path": "yy"}}
        # ll < bn
        # batch_config is the result after the first run
        reset(call_res, params)
        params["env"] = "SPACEX=GREAT"
        batch_config.update({"pf": "", "cf": "", "af": []})
        batch_config.update({"ll": 5, "kc": 5, "bn": 10})
        run_function_parts("a", {"batch": 10, "batching": ["a"]}, params)
        self.assertEqual(len(call_res), 1)
        self.assertEqual(call_res[0]["run_nb"], 1)
        self.assertEqual(call_res[0]["env"], "SPACEX=GREAT FUNC_PART=a BATCH=10 IU_RUN1=1")
        # ll = bn
        reset(call_res, params)
        batch_config.update({"ll": 10, "kc": 10, "bn": 10})
        run_function_parts("a", {"batch": 10, "batching": ["a"]}, params)
        self.assertEqual(len(call_res), 1)
        self.assertEqual(call_res[0]["run_nb"], 1)
        self.assertEqual(call_res[0]["env"], "FUNC_PART=a BATCH=10 IU_RUN1=1")
        # ll > bn and exact multiple
        reset(call_res, params)
        batch_config.update({"ll": 20, "kc": 10, "bn": 10})
        run_function_parts("a", {"batch": 10, "batching": ["a"]}, params)
        self.assertEqual(len(call_res), 2)
        self.assertListEqual([dic["run_nb"] for dic in call_res], [1, 2])
        self.assertListEqual(
            [dic["env"] for dic in call_res],
            ["FUNC_PART=a BATCH=10 IU_RUN1=1", "FUNC_PART=a BATCH=10 BATCH_LAST=1"],
        )
        # ll > bn and not multiple
        reset(call_res, params)
        batch_config.update({"ll": 22, "kc": 10, "bn": 10})
        run_function_parts("a", {"batch": 10, "batching": ["a"]}, params)
        self.assertEqual(len(call_res), 3)
        self.assertListEqual([dic["run_nb"] for dic in call_res], [1, 2, 3])
        self.assertListEqual(
            [dic["env"] for dic in call_res],
            [
                "FUNC_PART=a BATCH=10 IU_RUN1=1",
                "FUNC_PART=a BATCH=10",
                "FUNC_PART=a BATCH=10 BATCH_LAST=1",
            ],
        )


    def test_check_buildout(self):
        path = os.path.join(tempfile.mkdtemp(), "bldt")
        git = ["git", "-C", path, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", path], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "1"], check=True)
        subprocess.run(git + ["tag", "1.0"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "2"], check=True)
        subprocess.run(git + ["tag", "2.0"], check=True)
        self.assertTrue(check_buildout(path, "1.0", True))  # commit after tag
        self.assertTrue(check_buildout(path, "2.0", True))  # on tag
        subprocess.run(git + ["checkout", "-q", "1.0"], check=True)
        self.assertFalse(check_buildout(path, "2.0", True))  # before tag
        self.assertFalse(check_buildout(path, "3.0", True))  # unknown tag
        self.assertFalse(check_buildout(path, "1.0", False))  # no puppet log
        log = os.path.join(path, "puppet-buildout-bldt.log")
        with open(log, "w") as fh:
            fh.write("mr.developer: There have been errors\nmake: *** [Makefile:42: buildout] Error 1\n")
        self.assertFalse(check_buildout(path, "1.0", False))
        with open(log, "w") as fh:
            fh.write("Installing instance1.\nGenerated script '/srv/instances/bldt/bin/instance1'.\n")
        self.assertTrue(check_buildout(path, "1.0", False))
        os.utime(log, (0, 0))  # log older than the checkout
        self.assertFalse(check_buildout(path, "1.0", False))


class TestMigrateClient(unittest.TestCase):

    def setUp(self):
        self.basedir = tempfile.mkdtemp()
        patcher = patch("imio.updates.migrate_client.BASEDIR", self.basedir)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.basedir, "chimay_docs_31"))
        self.mig = Migration("chimay", datetime(2026, 12, 4, 20, 0), datetime(2026, 12, 7, 7, 30), doit=True)

    def test_fr_date(self):
        self.assertEqual(self.mig.slot, "du vendredi 4 décembre à 20 h au lundi 7 décembre à 7 h 30")

    def test_upgrade_and_parts(self):
        path = os.path.join(self.basedir, "chimay_docs_31")
        migrations = os.path.join(path, "parts/omelette/imio/dms/mail/migrations")
        os.makedirs(migrations)
        with open(os.path.join(migrations, "upgrades.zcml"), "w") as fh:
            fh.write('<genericsetup:upgradeStep source="3.0" destination="3.1.8"\n'
                     '    handler="imio.dms.mail.migrations.migrate_to_3_1.migrate" />\n'
                     '<genericsetup:upgradeStep source="3.1.7" destination="3.1.8a"\n'
                     '    handler="imio.dms.mail.migrations.migrate_to_3_1_8.migrate" />\n')
        with open(os.path.join(migrations, "migrate_to_3_1.py"), "w") as fh:
            fh.write("\n".join('if self.is_in_part("{}"):'.format(part) for part in "cdefghtabxy"))
        self.assertEqual(upgrade_destination(path), "3.1.8")
        self.assertEqual("".join(migration_parts(path, False)), "bcdefght")
        self.assertEqual("".join(migration_parts(path, True)), "abcdefghtxy")
        # what inspect finds in the buildout written by Puppet
        os.makedirs(os.path.join(path, "bin"))
        files = {
            "bin/instance-debug": "",
            "copy-data.sh": 'SOURCE_HOST="localhost"\nSOURCE_PATH="{}/chimay_docs_30"\n'.format(self.basedir),
            "buildout.cfg": "[buildout]\nextends =\n    buildout-main.cfg\n    sources-prod.cfg\n    solr.cfg\n",
            "port.cfg": "[port]\nplone-path = chimay\ninstance1-http = 8081\n",
        }
        for name, content in files.items():
            with open(os.path.join(path, name), "w") as fh:
                fh.write(content)
        self.mig.inspect()
        self.assertEqual((self.mig.solr, self.mig.destination, "".join(self.mig.parts), self.mig.plone, self.mig.port),
                         (True, "3.1.8", "abcdefghtxy", "chimay", "8081"))
        with open(os.path.join(path, "copy-data.sh"), "w") as fh:
            fh.write('SOURCE_HOST="docs008.prod.imio.be"\nSOURCE_PATH="/srv/instances/chimay_docs_30"\n')
        self.assertRaisesRegex(Failure, "on this VM", self.mig.inspect)

    def test_lock(self):
        status = ("chimay_docs_30-instance1        RUNNING   pid 12, uptime 1:00:00\n"
                  "chimay_docs_30-worker-amqp      STOPPED   Nov 30 09:00 AM\n"
                  "chimay_docs_300-instance1       RUNNING   pid 13, uptime 1:00:00\n")
        calls = []

        def run(*cmd, **kwargs):
            calls.append(" ".join(cmd))
            stopped = any(call.startswith("supervisorctl stop") for call in calls)
            out = status.replace("RUNNING", "STOPPED") if stopped else status
            return subprocess.CompletedProcess(cmd, 3, out if cmd == ("supervisorctl", "status") else "", "")

        conf = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.basedir, "chimay_docs_30"))
        with patch.object(self.mig, "run", run), patch("imio.updates.migrate_client.SUPERVISOR_CONF", conf):
            self.assertEqual(self.mig.programs("chimay_docs_30"), ["instance1", "worker-amqp"])
            self.assertEqual(self.mig.programs("chimay_docs_30", "RUNNING"), ["instance1"])
            for program, autostart in (("instance1", "false"), ("worker-amqp", "true")):
                with open(os.path.join(conf, "chimay_docs_30-{}.ini".format(program)), "w") as fh:
                    fh.write("[program:chimay_docs_30-{}]\nautostart={}\n".format(program, autostart))
            self.assertRaisesRegex(Failure, "didn't apply the lock", self.mig.lock, "chimay_docs_30")
            self.assertIn("supervisorctl stop chimay_docs_30-instance1 chimay_docs_30-worker-amqp", calls)
            self.assertTrue(os.path.exists(os.path.join(self.basedir, "chimay_docs_30/.maintenance")))
            with open(os.path.join(conf, "chimay_docs_30-worker-amqp.ini"), "w") as fh:
                fh.write("[program:chimay_docs_30-worker-amqp]\nautostart=false\n")
            calls[:] = []
            self.mig.lock("chimay_docs_30")
            self.assertIn("supervisorctl stop chimay_docs_30-instance1 chimay_docs_30-worker-amqp", calls)

    def test_update_instances(self):
        bindir = tempfile.mkdtemp()
        script = os.path.join(bindir, "update_instances")

        def fake(stdout, stderr="", sleep=0):
            with open(script, "w") as fh:
                fh.write("#!/bin/sh\nsleep {}\necho '{}'\necho '{}' >&2\n".format(sleep, stdout, stderr))
            os.chmod(script, 0o755)

        with patch("sys.argv", [os.path.join(bindir, "migrate_client")]):
            fake(">> Buildout {}/chimay_docs_31    (3.1.8)".format(self.basedir))
            self.assertIn("Buildout", self.mig.update_instances("chimay_docs_31", "-f", "upgrade"))
            fake(">> Buildout {}/chimay_docs_31".format(self.basedir), "!! Problem running 'upgrade' function")
            self.assertRaisesRegex(Failure, "Problem running", self.mig.update_instances, "chimay_docs_31")
            fake(">> Escaped buildouts: chimay_docs_31")  # zeoserver stopped
            self.assertRaisesRegex(Failure, "didn't find", self.mig.update_instances, "chimay_docs_31")
            fake("", sleep=5)
            self.assertRaisesRegex(Failure, "deadline", self.mig.update_instances, "chimay_docs_31", timeout=0.5)

    def test_run(self):
        calls = []

        def step(name, error=None):
            def run(*args, **kwargs):
                calls.append(name)
                if error:
                    raise Failure(error)
            return run

        for name in STEPS:
            setattr(self.mig, name, step(name))
        self.mig.inspect = self.mig.describe = lambda: None
        self.mig.lock = lambda bldt: calls.append("lock " + bldt)
        self.mig.supervisor = lambda command, bldt, programs: calls.append("{} {}".format(command, bldt))
        self.mig.banner = lambda bldt, delete, add=None: calls.append("banner {} {}".format(bldt, add and add[0]))
        # a first run with T0 already past would stop a live site right away
        with patch.object(self.mig, "at", datetime(2020, 1, 1)):
            self.assertIn("is past", self.mig())
        self.assertEqual(calls, [])
        # resumes after the last finished step
        self.mig.state["done"] = ["announce", "lock_new", "copy_ahead"]
        self.assertIn("migrated to 3.1", self.mig())
        self.assertEqual(calls, ["wait", "stop_old", "copy", "migrate", "reopen", "solr_sync"])
        # before T0: 3.0 untouched
        calls[:] = []
        self.mig.state["done"] = ["announce"]
        self.mig.lock_new = step("lock_new", "Puppet didn't apply the lock")
        self.assertIn("Still on 3.0", self.mig())
        self.assertEqual(calls, ["lock_new"])
        # after T0: 3.1 locked, 3.0 tells why it stays closed
        calls[:] = []
        self.mig.state["done"] = list(STEPS[:STEPS.index("migrate")])
        self.mig.migrate = step("migrate", "update_instances: !! Loop on FUNC_PARTS is broken")
        result = self.mig()
        self.assertIn("failed at migrate", result)
        self.assertIn("roll back", result)
        self.assertEqual(calls, ["migrate", "lock chimay_docs_31", "start chimay_docs_30",
                                 "banner chimay_docs_30 maintenance-failed", "stop chimay_docs_30"])
        # each closing action even if the other fails, and 3.0's zeoserver stopped again
        calls[:] = []
        self.mig.lock = step("lock", "Puppet didn't apply the lock")
        self.mig.banner = step("banner", "update_instances didn't find chimay_docs_30")
        result = self.mig()
        self.assertEqual(result.count("while closing"), 2)
        self.assertEqual(calls, ["migrate", "lock", "start chimay_docs_30", "banner", "stop chimay_docs_30"])


if __name__ == "__main__":
    unittest.main()
