"""Extend the pinned Docker seccomp allowlist for Chromium's namespace sandbox."""
import hashlib
import json
import sys
from pathlib import Path

MOBY_SHA256 = "536529b665dd0972c37bfb569f5d4ac8a53592e7b00752bc39ff063ca9864c74"
CHROME_NAMESPACES = {
    0x10000000,  # CLONE_NEWUSER
    0x20000000,  # CLONE_NEWPID
    0x40000000,  # CLONE_NEWNET
}
ALL_NAMESPACE_FLAGS = 0x7E020080

data = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(data).hexdigest() != MOBY_SHA256:
    raise SystemExit("The Docker seccomp profile checksum is incorrect")

profile = json.loads(data)
profile["syscalls"].append({
    "names": ["clone", "unshare"],
    "action": "SCMP_ACT_ALLOW",
    "args": [{
        "index": 0,
        "op": "SCMP_CMP_MASKED_EQ",
        "value": ALL_NAMESPACE_FLAGS & ~sum(CHROME_NAMESPACES),
        "valueTwo": 0,
    }],
})
profile["syscalls"].append({"names": ["chroot"], "action": "SCMP_ACT_ALLOW"})
json.dump(profile, sys.stdout)
