"""Audit the fixed Operator filter independently of Docker or provider access."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from test_runner import SRC
import operator_sandbox as sandbox
from runtime import digest


class SandboxTests(unittest.TestCase):
    def test_namespace_rules_and_sensitive_denials(self):
        raw = sandbox.nested_profile()
        self.assertEqual(digest(raw), sandbox.PROFILE_SHA)
        policy = json.loads(raw)
        self.assertEqual(policy["architectures"], ["SCMP_ARCH_X86_64"])
        self.assertEqual(policy["defaultAction"], "SCMP_ACT_ERRNO")
        allowed = {}
        for rule in policy["syscalls"]:
            if rule["action"] != "SCMP_ACT_ALLOW":
                self.assertEqual(rule, dict(names=["clone3"], action="SCMP_ACT_ERRNO", errnoRet=38))
                continue
            for name in rule["names"]:
                allowed.setdefault(name, []).append(rule.get("args"))
        self.assertFalse({"clone3", "setns", "bpf", "perf_event_open", "ptrace", "open_by_handle_at",
                          "io_uring_setup", "kexec_load", "init_module", "keyctl", "mount_setattr",
                          "fsopen", "move_mount", "open_tree", "reboot", "process_vm_writev"} & allowed.keys())
        self.assertEqual(allowed["clone"], [
            [dict(index=0, op="SCMP_CMP_MASKED_EQ", value=0x7e020000, valueTwo=0)],
            [dict(index=0, op="SCMP_CMP_EQ", value=0x78020011)]])
        self.assertEqual(allowed["unshare"], [[dict(index=0, op="SCMP_CMP_EQ", value=0x10000000)]])
        self.assertEqual(allowed["umount2"], [[dict(index=1, op="SCMP_CMP_EQ", value=2)]])
        for args in allowed["mount"]:
            self.assertEqual(args[0]["index"], 3)
            if args[0]["op"] == "SCMP_CMP_EQ":
                self.assertIn(args[0]["value"], {6, 10, 14, 0x8c000, 0x4c000, 0x9000, 0xd000, 0xc0edd000})
            else:
                self.assertEqual(args, [dict(index=3, op="SCMP_CMP_MASKED_EQ",
                                             value=0xffdff3f2, valueTwo=0x9022)])

    def test_profile_is_private_and_never_falls_back(self):
        options = sandbox.OperatorOptions.nested()
        with sandbox.docker_options(sandbox.OperatorOptions()) as flags:
            self.assertEqual(flags, [])
        with patch("operator_sandbox.platform.machine", return_value="x86_64"):
            with sandbox.docker_options(options) as flags:
                self.assertEqual(flags[0], "--read-only")
                path = Path(flags[1].split("seccomp=")[1])
                self.assertEqual(digest(path.read_bytes()), sandbox.PROFILE_SHA)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertFalse(path.exists())
            with patch("operator_sandbox.nested_profile", return_value=b"changed"), self.assertRaises(ValueError):
                with sandbox.docker_options(options):
                    self.fail("Modified policy accepted")
        with patch("operator_sandbox.platform.machine", return_value="aarch64"), self.assertRaises(ValueError):
            with sandbox.docker_options(options):
                self.fail("Unsupported architecture accepted")
        for flags in [options.flags() + ["--nested-bubblewrap"], options.flags()[:-1] + ["changed"],
                      options.flags()[1:], ["--operator-sandbox", "/tmp/file.json"]]:
            with self.assertRaises(ValueError):
                sandbox.OperatorOptions.from_flags(flags)
