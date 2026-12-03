#!/usr/bin/env python3
"""Check an opt-in extension image against its contract (docs/EXTENSIONS.md).

The quick check (default) runs the extension's probe in the image without any
capability or network. The functional check (--functional) also checks this
Docker engine: the kernel feature with NET_ADMIN in a disposable namespace,
then a delay that the helper applies, changes and removes inside the network
namespace of a container from each --target image. Each --selector adds a
selector profile of the contract: a delay and a loss that only the selected
peers, families and ports of a target's egress get, and the lifecycle of the
owned qdisc and filter hierarchy. --rate adds the optional bandwidth profile:
whether the image's tc parses netem's rate and queue limit (without any
capability), and with --functional whether this engine's kernel keeps them and
a rate limits only the selected peers of each target's egress.
--packet-faults adds the optional packet-fault profile in the same stages:
netem's reorder, duplicate and corrupt with correlations, and with
--functional each fault's effect on the selected peers of each target's
egress, observed in the receiver's kernel counters.

For the packet-capture helper, --functional runs a capture scenario with each
--target: a helper in the target container's namespace on a private bridge,
as the image's own user with NET_RAW alone, captures TCP between a peer and
that namespace with an explicit interface, filter and snaplen. It checks the
readiness line, the selected flow in both directions without an excluded
flow, a stop by SIGTERM with the file flushed and the statistics, a valid
empty capture, the packet bound, and that an invalid filter, a missing
interface and a missing NET_RAW are refused, each with its own kind.

The blockio helper has only a quick check, which is also its publication
gate: root, no capabilities or network, and user-space help/version and Python
supervision checks only. It never opens host devices or queries the kernel
device-mapper targets.

The insmoder helper also has only a quick check, its publication gate: root,
no capabilities, network, module input or state, its executables and help, a
refusal without a plan, and no module payload or compiler in the image. It
never queries the kernel or inserts a module.

The clock helper is a file source that never runs. Its quick check, which is
also its publication gate, reads the image's filesystem through the engine
without starting a container: exactly one interposer, the libfaketime default
build, with its manifest and the manifest's hash, no executable, no exported
syscall() and no glibc symbol version above the stated bound. Each --target
(a Ceph image) then gets the interposer copied into a container of it, as a
module places it, and python3 there must show a +0 and a +3600 timestamp file
in its public realtime clock while CLOCK_MONOTONIC stays unchanged.

The clock-probe helper, a retained research helper that is not published,
has only the quick check: its probe runs as root without capabilities or
network and checks the compiler, the build manifest of the two pinned
libfaketime builds, and that each build loads and shifts one clock path of one
process.
"""
import argparse
import base64
from datetime import datetime, timezone
import errno
import hashlib
import ipaddress
import json
from pathlib import Path
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid

import check

HERE = Path(__file__).resolve().parent
# Each extension's quick probe, the user that runs it and the capabilities it
# gets in a container without a network: the netem helper runs as root with
# none; the capture helper as the unprivileged user of its image with
# NET_RAW, which its tcpdump needs to start at all; the clock-probe helper runs
# as root with none; the blockio and insmoder helpers also run as root with
# none. The clock helper runs nothing: its probe is the load script that runs
# in each target.
# A published helper names the check level that gates its publication: the
# functional check for netem and capture, the quick check for blockio and
# insmoder, whose contracts are the presence of the executables and options
# their consumers run, and for clock, whose contract is the files its consumer
# copies.
# Each extension also names every check its quick probe must report: a probe
# that reports COMPLETE without one of them is incomplete, and publication
# requires each of them to pass.
QUICK_CHECKS = {
    "netem": ("path:sh", "path:sleep", "path:tc", "path:ip", "path:python3", "sleep-infinity", "version:tc",
              "version:ip", "json:tc-qdisc", "json:tc-filter", "json:ip-link", "json:ip-address", "json:ip-route",
              "netem-parser", "prio-parser", "u32-parser:ip", "u32-parser:ip6", "python-runtime", "writable:/tmp"),
    "capture": ("path:sh", "path:sleep", "path:tcpdump", "path:python3", "sleep-infinity", "version:tcpdump",
                "user:unprivileged", "file-capability:net_raw", "filter:compile", "filter:compile-ip6",
                "filter:invalid", "capture:loopback", "python-runtime", "writable:/tmp"),
    "blockio": ("path:sh", "path:sleep", "path:python3", "path:dmsetup", "path:losetup", "path:blockdev",
                "sleep-infinity", "cli:dmsetup", "cli:losetup", "cli:blockdev", "version:losetup",
                "version:blockdev", "user:root", "python-runtime", "writable:/tmp"),
    "clock-probe": ("path:sh", "path:sleep", "path:python3", "path:gcc", "path:nm", "path:clock-probe-build-info",
                    "sleep-infinity", "version:gcc", "python-runtime", "writable:/tmp", "manifest",
                    "symbol:syscall", "load:shift"),
    "insmoder": ("path:sh", "path:python3", "path:insmod", "path:modinfo", "path:insmoder", "version:kmod",
                 "cli:modinfo", "cli:insmoder", "contract:refuses-missing-input", "user:root", "python-runtime",
                 "payload:none", "builder:none"),
    "clock": ("file:manifest", "file:interposer", "interposer:single", "executables:none", "manifest",
              "manifest:default-build", "hash", "elf", "symbol:syscall", "glibc-bound"),
}
EXTENSIONS = {"netem": {"contract": "1", "probe": HERE / "extensions" / "netem" / "check-netem.sh", "user": "0:0",
                        "caps": (), "published": True, "gate": "functional"},
              "capture": {"contract": "1", "probe": HERE / "extensions" / "capture" / "check-capture.sh",
                          "user": None, "caps": ("NET_RAW",), "published": True, "gate": "functional"},
              "blockio": {"contract": "1", "probe": HERE / "extensions" / "blockio" / "check-blockio.sh",
                          "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "insmoder": {"contract": "1", "probe": HERE / "extensions" / "insmoder" / "check-insmoder.sh",
                           "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "clock": {"contract": "1", "probe": HERE / "extensions" / "clock" / "check-clock-load.py",
                        "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "clock-probe": {"contract": "1", "probe": HERE / "extensions" / "clock-probe" / "check-clock-probe.sh",
                              "user": "0:0", "caps": (), "published": False}}
# The helpers that image/publish.py publishes, each gated by its own check on
# both architectures.
PUBLISHED = tuple(name for name, spec in EXTENSIONS.items() if spec["published"])
# The checks that exist only for the netem helper.
NETEM_ONLY = ("selector", "rate", "packet_faults")
LABEL = "io.ceph-testcontainers.extension-check"
HANDLE = "c7e1:"
PORT = 7000
RESPONSE = 1024
SAMPLES = 9

# Peer-selective profiles of contract 1 (docs/EXTENSIONS.md). Each leaf selects
# the target's egress to one (family, peer, TCP port), with an optional
# fourth member that says what the port is: "dport" (the default), the TCP
# destination port; "sport", the TCP source port, so that a leaf selects what
# a server in the target sends back to a peer that connected to it; or
# "setup", the destination port of TCP segments with SYN set only, so that a
# leaf selects connection setup and leaves established connections alone.
ROOT, CHILD, BAND = "7e00:", "7e10:", "7e00:3"
SELECTED_PORT, OTHER_PORT, REVERSE_PORT = 7000, 7001, 6999
PEERS = ("peer-b", "peer-c", "peer-d")
MATCHES = ("dport", "sport", "setup")
SELECTORS = {"ipv4-tcp-u32": [(4, "peer-b", SELECTED_PORT)],
             "ipv6-tcp-u32": [(6, "peer-b", SELECTED_PORT)],
             "multi-peer-u32": [(4, "peer-b", SELECTED_PORT), (4, "peer-c", OTHER_PORT), (6, "peer-b", SELECTED_PORT)],
             "tcp-sport-u32": [(4, "peer-b", SELECTED_PORT, "sport"), (6, "peer-b", SELECTED_PORT, "sport")],
             "tcp-setup-u32": [(4, "peer-b", SELECTED_PORT, "setup"), (6, "peer-b", SELECTED_PORT, "setup")]}
# The TCP flags byte (header byte 13) and its SYN bit. tc packs a
# "match u8 0x02 0x02 at <offset>" key into the word that holds the byte.
TCP_FLAGS, TCP_SYN = 13, 0x02
FOREIGN_PREF = 20
SELECTOR_SAMPLES, CONTROL_SAMPLES = 5, 3
LOSS_TIMEOUT = 0.8
DRAIN_BUDGET = 2.0
DRAIN_POLL = 0.05

# The optional bandwidth profile (docs/EXTENSIONS.md): netem's rate and queue
# limit in the owned child, for the selected peers of a target's egress. tc
# takes the rate in bit/s and prints it in bytes/s.
RATE_HANDLE = "c7e3:"
RATE_PROBE_BIT, RATE_PROBE_LIMIT = 1000000, 100
RATE_LEAVES = [(4, "peer-b", SELECTED_PORT), (6, "peer-b", SELECTED_PORT)]
RATE_CONTROL = "peer-c"
DEFAULT_QUEUE_LIMIT = 1000
QUEUE_PROBE_LIMIT = 5
RATE_DELAY_MS = 50
RATE_TRANSFER_SECONDS = 2
# Measured goodput bounds, as fractions of the configured rate: a rate counts
# Ethernet, IP and TCP headers, so goodput stays under it, and a path without
# the rate must be clearly faster.
RATE_CEILING, RATE_FLOOR, COMPOSED_FLOOR, UNSHAPED_FLOOR = 1.05, 0.5, 0.25, 4.0

# The optional packet-fault profile (docs/EXTENSIONS.md): netem's reorder,
# duplicate and corrupt, each with a correlation, in the owned child for the
# selected peers of a target's egress. The netem options are those that the
# Go module sends: a delay in microseconds, then the faults, then a rate. tc
# (iproute2 6.1) drops a duplicate's correlation silently without a delay, so
# a duplicate with a correlation always follows "delay <time> <jitter> 0%",
# which is "delay 0us 0us 0%" without a delay.
FAULT_HANDLE = "c7e4:"
FAULTS = ("reorder", "duplicate", "corrupt")


def fault_spec(netem, faults, delay_ms=0, rate_bit=0):
    """A requested netem child: its options, delay, rate, and each fault's
    [percent, correlation]. A reorder takes gap 1, as tc sets it."""
    return {"netem": netem, "delay_ms": delay_ms, "jitter_ms": 0, "rate_bit": rate_bit,
            "faults": {name: faults.get(name) for name in FAULTS}, "gap": 1 if "reorder" in faults else 0}


FAULT_PROBES = {
    "every-fault": fault_spec(["delay", "10000us", "0us", "0%", "reorder", "25%", "50%", "duplicate", "3%", "10%", "corrupt", "2%", "5%"],
                              {"reorder": [25, 50], "duplicate": [3, 10], "corrupt": [2, 5]}, 10),
    "zero-delay-duplicate": fault_spec(["delay", "0us", "0us", "0%", "duplicate", "3%", "10%"], {"duplicate": [3, 10]}),
}
# The encoding that loses the duplicate's correlation with iproute2 6.1; the
# kernel stage records what it installs and never relies on it.
PLAIN_DUPLICATE = ["duplicate", "3%", "10%"]
# tc refuses a reorder without a delay before it asks the kernel.
REORDER_WITHOUT_DELAY = ["reorder", "25%", "50%"]
# The target scenario's effects, each observed in the receiver's kernel
# counters: a reordered segment arrives ahead of the delayed ones and waits in
# the out-of-order queue; a duplicate segment is acknowledged with a D-SACK;
# a corrupted segment fails its checksum. A corrupted bit in an Ethernet or
# IPv6 header, or an IPv4 header that the bridge drops first, never reaches
# the receiver's counters, so corruption is checked at 20%.
FAULT_EFFECTS = {
    "reorder": dict(fault_spec(["delay", "10000us", "reorder", "25%", "25%"], {"reorder": [25, 25]}, 10),
                    counters=["ofo_queue"]),
    "duplicate": dict(fault_spec(["delay", "0us", "0us", "0%", "duplicate", "50%", "10%"], {"duplicate": [50, 10]}),
                      counters=["dsack_sent"]),
    "corrupt": dict(fault_spec(["corrupt", "20%", "10%"], {"corrupt": [20, 10]}), counters=["csum_errors"]),
    "composed": dict(fault_spec(["delay", "5000us", "0us", "0%", "duplicate", "50%", "10%", "corrupt", "20%", "10%",
                                 "rate", "100000000bit", "limit", "1000"],
                                {"duplicate": [50, 10], "corrupt": [20, 10]}, 5, 100000000),
                     counters=["dsack_sent", "csum_errors"]),
}
# Compositions that the profile does not offer, with the reason; a module
# refuses them before it changes anything.
FAULT_UNSUPPORTED = {
    "reorder without delay": "netem reorders by sending some packets ahead of the delayed ones; tc refuses it",
    "reorder with jitter": "a jitter reorders packets by itself, and the two cannot be told apart",
    "reorder with rate": "netem sends the reordered packets past the rate limit",
}
FAULT_LEAVES = [(4, "peer-b", SELECTED_PORT), (6, "peer-b", SELECTED_PORT)]
FAULT_CONTROL = "peer-c"
FAULT_TRANSFER_BYTES = 8000000
FAULT_TRANSFER_TIMEOUT = 60
# A selected transfer must raise its effect's counter by at least
# EFFECT_FLOOR and by EFFECT_MARGIN over its noise: the most that a baseline
# transfer raised it. A transfer without the fault may exceed the noise by
# CONTROL_ALLOWANCE. Natively, selected transfers of 8 MB raised their
# effect's counter by 113 or more, and transfers without the fault by at most
# 5; with 4 MB, a reorder once raised it by only 22.
EFFECT_FLOOR, EFFECT_MARGIN, CONTROL_ALLOWANCE = 20, 15, 10
# The receiver's raw counters, and the effect counters made of them.
RAW_COUNTERS = {"TcpExt": ("TCPOFOQueue", "TCPDSACKOldSent", "TCPDSACKOfoSent"), "IpExt": ("InCsumErrors",),
                "Tcp": ("InCsumErrors", "InErrs", "InSegs")}
EFFECT_COUNTERS = {"ofo_queue": ("TcpExt.TCPOFOQueue",),
                   "dsack_sent": ("TcpExt.TCPDSACKOldSent", "TcpExt.TCPDSACKOfoSent"),
                   "csum_errors": ("Tcp.InCsumErrors", "IpExt.InCsumErrors")}

# Answers every connection with RESPONSE bytes; runs in the target namespace.
SERVER = """import socket
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", %d))
s.listen(64)
while True:
    c, _ = s.accept()
    try:
        c.recv(64)
        c.sendall(b"x" * %d)
    finally:
        c.close()
""" % (PORT, RESPONSE)

# Answers every request of every connection on each port given, over IPv4
# and IPv6: each "ping" line gets RESPONSE bytes, until the client closes, so
# one connection can carry requests before and after a selector exists.
PEER_SERVER = """import socket, sys, threading
def answer(c):
    try:
        with c:
            pending = b""
            while True:
                chunk = c.recv(64)
                if not chunk:
                    break
                pending += chunk
                while b"\\n" in pending:
                    _, pending = pending.split(b"\\n", 1)
                    c.sendall(b"x" * %d)
    except OSError:
        pass
def serve(port):
    s = socket.socket(socket.AF_INET6)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    s.bind(("::", port))
    s.listen(64)
    while True:
        c, _ = s.accept()
        threading.Thread(target=answer, args=(c,), daemon=True).start()
threads = [threading.Thread(target=serve, args=(int(port),)) for port in sys.argv[1:]]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
""" % RESPONSE

# Times fresh requests and reports each outcome; a timeout is a result.
SELECT_CLIENT = """import json, socket, sys, time
host, port, count, size, timeout = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5])
outcomes, times = [], []
for _ in range(count):
    start = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout) as c:
            c.sendall(b"ping\\n")
            data = b""
            while len(data) < size:
                chunk = c.recv(4096)
                if not chunk:
                    break
                data += chunk
        outcome = "answered" if len(data) == size else "short"
    except socket.timeout:
        outcome = "timeout"
    except OSError as error:
        outcome = "error: " + str(error)
    elapsed = (time.monotonic() - start) * 1000
    outcomes.append(outcome)
    if outcome == "answered":
        times.append(elapsed)
times.sort()
print(json.dumps({"count": count, "answered": len(times), "outcomes": sorted(set(outcomes)),
                  "median_ms": times[len(times) // 2] if times else None, "elapsed_ms": elapsed}))
"""

# Holds one connection open and times requests on it: it connects once and
# prints {"connected": true}, then answers each "COUNT TIMEOUT" line on its
# standard input with a result shaped like SELECT_CLIENT's. A timeout ends
# the connection, so later requests report "closed".
PERSISTENT_CLIENT = """import json, socket, sys, time
host, port, size = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
c = socket.create_connection((host, port), timeout=10)
print(json.dumps({"connected": True}), flush=True)
for line in sys.stdin:
    count, timeout = int(line.split()[0]), float(line.split()[1])
    outcomes, times = [], []
    for _ in range(count):
        start = time.monotonic()
        if c is None:
            outcomes.append("closed")
            continue
        try:
            c.settimeout(timeout)
            c.sendall(b"ping\\n")
            data = b""
            while len(data) < size:
                chunk = c.recv(4096)
                if not chunk:
                    break
                data += chunk
            outcome = "answered" if len(data) == size else "short"
        except socket.timeout:
            outcome = "timeout"
        except OSError as error:
            outcome = "error: " + str(error)
        if outcome != "answered":
            c.close()
            c = None
        outcomes.append(outcome)
        if outcome == "answered":
            times.append((time.monotonic() - start) * 1000)
    times.sort()
    print(json.dumps({"count": count, "answered": len(times), "outcomes": sorted(set(outcomes)),
                      "median_ms": times[len(times) // 2] if times else None}), flush=True)
"""

# Receives whole transfers on each port given, over IPv4 and IPv6, and
# answers each with the byte count, the SHA-256 and the address it came from.
SINK = """import hashlib, json, socket, sys, threading
def receive(c, address):
    try:
        digest, count = hashlib.sha256(), 0
        while True:
            chunk = c.recv(65536)
            if not chunk:
                break
            digest.update(chunk)
            count += len(chunk)
        c.sendall(json.dumps({"bytes": count, "sha256": digest.hexdigest(), "from": address[0]}).encode())
    except OSError:
        pass
    finally:
        c.close()
def serve(port):
    s = socket.socket(socket.AF_INET6)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    s.bind(("::", port))
    s.listen(64)
    while True:
        c, address = s.accept()
        threading.Thread(target=receive, args=(c, address), daemon=True).start()
threads = [threading.Thread(target=serve, args=(int(port),)) for port in sys.argv[1:]]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
"""

# Sends a deterministic payload to each host and port given, one after the
# other or all at once, and reports what the sink received. Runs in the
# target's namespace, so the payload leaves through the target's interface.
SENDER = """import hashlib, json, socket, sys, threading, time
size, timeout, together = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] == "together"
paths = [sys.argv[index:index + 3] for index in range(4, len(sys.argv), 3)]
def send(host, port, seed, result):
    block = hashlib.sha256(seed.encode()).digest() * 2048
    digest, sent = hashlib.sha256(), 0
    result.update(host=host, port=int(port), error=None)
    start = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as c:
            result["connect_ms"] = (time.monotonic() - start) * 1000
            result["family"] = 6 if c.family == socket.AF_INET6 else 4
            result["local"] = c.getsockname()[0]
            while sent < size:
                chunk = block[:size - sent]
                c.sendall(chunk)
                digest.update(chunk)
                sent += len(chunk)
            c.shutdown(socket.SHUT_WR)
            answer = b""
            while True:
                chunk = c.recv(4096)
                if not chunk:
                    break
                answer += chunk
        receipt = json.loads(answer.decode())
        result.update(received=receipt["bytes"], received_sha256=receipt["sha256"], seen_from=receipt["from"])
    except (OSError, ValueError, KeyError) as error:
        result["error"] = type(error).__name__ + ": " + str(error)
    elapsed = time.monotonic() - start
    result.update(sent=sent, sha256=digest.hexdigest(), elapsed_ms=elapsed * 1000,
                  goodput_Bps=sent / elapsed if elapsed > 0 else None)
results = [{} for _ in paths]
start = time.monotonic()
threads = [threading.Thread(target=send, args=tuple(path) + (result,)) for path, result in zip(paths, results)]
for thread in threads:
    thread.start()
    if not together:
        thread.join()
for thread in threads:
    thread.join()
wall = time.monotonic() - start
print(json.dumps({"size": size, "together": together, "wall_ms": wall * 1000,
                  "aggregate_Bps": sum(r["sent"] for r in results) / wall if wall > 0 else None,
                  "transfers": results}))
"""

# Helper-side reads that need only the contract's python3.
NAMESPACE = 'import os; print(os.readlink("/proc/self/ns/net"))'
KERNEL = "import os; print(os.uname().release)"

# The kernel's TCP and IP counters of the namespace it runs in, as JSON
# tables; /proc/net/netstat and /proc/net/snmp list each table as a line of
# names and a line of values.
COUNTERS = """import json
tables = {}
for path in ("/proc/net/netstat", "/proc/net/snmp"):
    lines = open(path).read().splitlines()
    for names, values in zip(lines[::2], lines[1::2]):
        table, names = names.split(":", 1)
        tables[table] = dict(zip(names.split(), (int(value) for value in values.split(":", 1)[1].split())))
print(json.dumps(tables))
"""

# The checksum and offload settings of an interface, through the legacy
# ethtool ioctls, which need no capability. Context only: an image without
# fcntl or an interface without the ioctl reports why.
OFFLOADS = """import ctypes, fcntl, json, socket, struct, sys
out = {}
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
for name, command in (("rx_checksum", 0x14), ("tx_checksum", 0x16), ("scatter_gather", 0x18), ("tso", 0x1e),
                      ("gso", 0x23), ("gro", 0x2b)):
    value = ctypes.create_string_buffer(struct.pack("II", command, 0), 8)
    try:
        fcntl.ioctl(s.fileno(), 0x8946, struct.pack("16sP16x", sys.argv[1].encode(), ctypes.addressof(value)))
        out[name] = bool(struct.unpack("II", value.raw[:8])[1])
    except OSError as error:
        out[name] = "unavailable: " + str(error)
print(json.dumps(out))
"""

# Waits until the server in the target's namespace accepts connections.
READY = """import socket, sys, time
deadline = time.monotonic() + 30
while True:
    try:
        socket.create_connection((sys.argv[1], int(sys.argv[2])), 2).close()
        break
    except OSError:
        if time.monotonic() > deadline:
            raise
        time.sleep(0.2)
"""

# Times whole requests from another container: connect, send, read the answer.
CLIENT = """import json, socket, sys, time
host, port, count, size = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
times = []
for _ in range(count):
    start = time.monotonic()
    with socket.create_connection((host, port), timeout=10) as c:
        c.sendall(b"ping\\n")
        data = b""
        while len(data) < size:
            chunk = c.recv(4096)
            if not chunk:
                break
            data += chunk
    if len(data) != size:
        raise SystemExit("short answer: %d bytes" % len(data))
    times.append((time.monotonic() - start) * 1000)
times.sort()
print(json.dumps({"count": count, "median_ms": times[count // 2], "min_ms": times[0], "max_ms": times[-1]}))
"""


class CheckError(check.CheckError):
    """A failed check, with the kind of failure for the report."""

    def __init__(self, message, kind="checker_failure"):
        super().__init__(message)
        self.kind = kind


def rate_kbit(value):
    """A rate in kbit/s from 64 kbit/s to 10 Gbit/s; whole kbit/s are whole bytes per second."""
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a whole number of kbit/s") from error
    if not 64 <= number <= 10000000:
        raise argparse.ArgumentTypeError("must be from 64 to 10000000 kbit/s")
    return number


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extension", choices=tuple(EXTENSIONS), required=True)
    parser.add_argument("--image", required=True, metavar="REF", help="Extension helper image")
    parser.add_argument("--platform", choices=("linux/arm64", "linux/amd64"),
                        help="Reject other platforms; otherwise record each local image's platform")
    parser.add_argument("--functional", action="store_true",
                        help="Also check the kernel feature and a delay inside each target's namespace")
    parser.add_argument("--target", action="append", default=[], metavar="REF",
                        help="With --functional, a Ceph image whose container namespace the helper joins; for "
                             "clock, a Ceph image that the interposer is loaded in; repeat")
    parser.add_argument("--selector", action="append", default=[], choices=tuple(SELECTORS),
                        help="With --functional, also check a selector profile in each target; repeat")
    parser.add_argument("--rate", action="store_true",
                        help="Also check the optional bandwidth profile: tc's netem rate and queue limit, and with "
                             "--functional the kernel and a rate in each target")
    parser.add_argument("--rate-kbit", type=rate_kbit, default=16000, metavar="KBIT",
                        help="With --rate and --functional, the rate of the target scenario in kbit/s (default 16000)")
    parser.add_argument("--packet-faults", action="store_true",
                        help="Also check the optional packet-fault profile: tc's netem reorder, duplicate and corrupt "
                             "with correlations, and with --functional the kernel and each fault in each target")
    parser.add_argument("--delay-ms", type=check.positive_number, default=200, metavar="MS")
    parser.add_argument("--capture-experiments", action="store_true",
                        help="With --functional for capture: also run the end-state experiments, which never gate")
    parser.add_argument("--output-dir", type=Path, help="Fresh report directory (default: artifacts/extension-check-UUID)")
    parser.add_argument("--probe-timeout", type=check.positive_number, default=120, metavar="SECONDS")
    args = parser.parse_args(argv)
    if args.extension == "clock" and args.functional:
        parser.error("--extension clock has only the quick check; its --target images get the interposer loaded")
    if args.target and not args.functional and args.extension != "clock":
        parser.error("--target requires --functional")
    if args.functional and not args.target:
        parser.error("--functional requires at least one --target")
    if args.selector and not args.functional:
        parser.error("--selector requires --functional")
    if args.extension in ("clock-probe", "blockio", "insmoder") and (args.functional or args.target):
        parser.error("--extension " + args.extension + " has only the quick check; --functional and --target belong to "
                     "netem and capture")
    if args.extension != "netem" and any(getattr(args, option) for option in NETEM_ONLY):
        parser.error("--extension " + args.extension + " has no --selector, --rate or --packet-faults; "
                     "they belong to netem")
    if args.image.startswith("-") or any(target.startswith("-") for target in args.target):
        parser.error("image references cannot start with -")
    return args


def docker(*command, timeout=120, check_exit=True):
    """Run a Docker command; return (exit code, combined output)."""
    try:
        result = subprocess.run(["docker", *command], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise CheckError("Docker command timed out: docker " + " ".join(command), "timeout") from error
    output = result.stdout + result.stderr
    if check_exit and result.returncode:
        raise CheckError("Command failed: docker " + " ".join(command) + "\n" + output)
    return result.returncode, output


def parse_probe(output, name):
    """CHECK, FAILURE and VERSION lines of an extension probe."""
    checks, versions, failures = [], {}, {}
    for line in output.splitlines():
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        if fields[0] == "CHECK":
            checks.append({"name": fields[2], "status": fields[1]})
        elif fields[0] == "FAILURE":
            failures[fields[2]] = fields[1]
        elif fields[0] == "VERSION":
            versions[fields[1]] = fields[2]
    if not checks:
        raise CheckError("The probe returned no checks")
    for item in checks:
        if item["status"] != "passed":
            item.update(failure_stage="quick:" + item["name"],
                        failure_kind=failures.get(item["name"], "quick_failure"))
    complete = "COMPLETE\t" + name in output.splitlines() and not probe_gaps(checks, name)
    return checks, versions, complete


def probe_gaps(checks, name):
    """The required quick checks of an extension that a probe did not report
    exactly once."""
    reported = [item["name"] for item in checks]
    return [check for check in QUICK_CHECKS[name] if reported.count(check) != 1]


def probe(extension, image, args, output):
    """Run the probe with no capabilities and no network."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    log = output / "quick.log"
    try:
        # The contract asks for sh on PATH, not for /bin/sh. Without a user,
        # the image's own user runs the probe.
        user = EXTENSIONS[extension]["user"]
        caps = ["--cap-add=" + cap for cap in EXTENSIONS[extension]["caps"]]
        docker("create", "--name", container, "--label", LABEL + "=quick", "--pull=never", "--network=none",
               "--cap-drop=ALL", *caps, *(["--user=" + user] if user else []), "--interactive", "--platform",
               image["platform"], "--entrypoint=sh", image["image_id"], "-s")
        try:
            result = subprocess.run(["docker", "start", "--attach", "--interactive", container],
                                    input=EXTENSIONS[extension]["probe"].read_text(), capture_output=True,
                                    text=True, timeout=args.probe_timeout)
        except subprocess.TimeoutExpired as error:
            raise CheckError("The probe timed out", "timeout") from error
        log.write_text(result.stdout + result.stderr)
        checks, versions, complete = parse_probe(result.stdout, extension)
        passed = result.returncode == 0 and complete and all(c["status"] == "passed" for c in checks)
        image.update(checks=checks, versions=versions, log=log.name, exit_code=result.returncode,
                     status="passed" if passed else "failed")
        if not complete:
            missing = probe_gaps(checks, extension)
            image["error"] = "The probe did not finish all checks" + (
                ": missing or repeated " + ", ".join(missing) if missing else "")
    finally:
        image["cleanup"] = remove_container(container)


# What runc prints, as the container's own output, when the kernel refuses to
# execute a file whose effective file capability the bounding set lacks.
EXEC_REFUSED = re.compile(r"exec (/[^\s:]*/)?tcpdump: operation not permitted")


def exec_refusal(container, timeout=120):
    """Start a created container whose entrypoint is tcpdump, without NET_RAW.
    Only the runtime's refusal to execute tcpdump counts as refused: the
    container must have started (no Docker or runtime setup error) and exited
    with runc's status 255 and its exec message alone, not with an error of
    tcpdump itself. ran is false when Docker or the runtime never ran the
    container's process, which says nothing about the image."""
    code, text = docker("start", "--attach", container, timeout=timeout, check_exit=False)
    state = json.loads(docker("container", "inspect", "--format", "{{json .State}}", container,
                              timeout=timeout)[1])
    state = {key: state.get(key) for key in ("ExitCode", "Error", "StartedAt")}
    started = bool(state["StartedAt"]) and not state["StartedAt"].startswith("0001-")
    ran = started and not state["Error"] and code == state["ExitCode"]
    refused = ran and state["ExitCode"] == 255 and EXEC_REFUSED.fullmatch(text.strip()) is not None
    return {"exit_code": code, "output": text, "state": state, "ran": ran, "refused": refused}


def capture_refusal(image, output):
    """Without NET_RAW, the capture helper's tcpdump must not start at all:
    the kernel refuses to execute a file capability that the bounding set
    lacks. Only the refusal described by exec_refusal() passes."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"name": "refused-without-net_raw"}
    try:
        docker("create", "--name", container, "--label", LABEL + "=quick", "--pull=never", "--network=none",
               "--cap-drop=ALL", "--platform", image["platform"], "--entrypoint=tcpdump", image["image_id"],
               "--version")
        refusal = exec_refusal(container)
        (output / "refusal.log").write_text(refusal["output"])
        result.update(exit_code=refusal["exit_code"], state=refusal["state"])
        if not refusal["ran"]:
            raise CheckError("The refusal container did not run: docker start exited %s, state %s: %s"
                             % (refusal["exit_code"], json.dumps(refusal["state"]), refusal["output"].strip()[:500]))
        result["status"] = "passed" if refusal["refused"] else "failed"
        if not refusal["refused"]:
            result.update(failure_stage="quick:refused-without-net_raw", failure_kind="quick_failure")
    except check.CheckError as error:
        # A container that Docker could not create, start or inspect says
        # nothing about the image.
        result.update(status="failed", error=str(error), failure_stage="quick:refused-without-net_raw",
                      failure_kind="checker_failure")
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", failure_kind="checker_failure")
    return result


# The clock helper (docs/EXTENSIONS.md) is a file source and never runs. Its
# quick check reads the image's filesystem through the engine, as a module
# copies the interposer and the manifest out of a created container, and
# judges the files here. With --target, it then loads the interposer in a
# container of each Ceph image, where a module places it.
CLOCK_ROOT = "/opt/ceph-testcontainers/clock"
CLOCK_MANIFEST = CLOCK_ROOT + "/build.json"
CLOCK_INTERPOSER = CLOCK_ROOT + "/libfaketime.so.1"
# The oldest glibc of the Ceph images the Go library supports: CentOS Stream 9,
# which the official images of 19.2.5 and 20.2.4 and their role images use.
CLOCK_GLIBC_BOUND = (2, 34)
# The machine name and ELF e_machine of each platform.
CLOCK_MACHINES = {"linux/amd64": ("x86_64", 62), "linux/arm64": ("aarch64", 183)}
# Files that the engine itself places into every exported container.
CLOCK_ENGINE_FILES = ("/.dockerenv", "/etc/hostname", "/etc/hosts", "/etc/mtab", "/etc/resolv.conf")
CLOCK_ENGINE_TREES = ("/dev/", "/proc/", "/sys/")
# Where the load check places the interposer in a target container.
CLOCK_LOAD_PATH = "/tmp/libfaketime.so.1"
# The samples of the load check: name, timestamp file content and the offset
# that the child's realtime clock must show, in seconds (None: uninstrumented).
CLOCK_SAMPLES = (("reference", None, None), ("+0", "+0", 0), ("+3600", "+3600", 3600))
CLOCK_BOUND = 5
HEX40 = re.compile(r"[0-9a-f]{40}")
HEX64 = re.compile(r"[0-9a-f]{64}")
GLIBC_VERSION = re.compile(r"GLIBC_([0-9]+)\.([0-9]+)(?:\.([0-9]+))?")


def clock_members(archive):
    """The members of an exported container filesystem: absolute path ->
    {"type", "mode"}, with "data" for the manifest and the interposer."""
    import tarfile
    members = {}
    with tarfile.open(archive) as tar:
        for member in tar:
            name = member.name[2:] if member.name.startswith("./") else member.name
            path = "/" + name.strip("/")
            kind = ("file" if member.isreg() else "directory" if member.isdir() else
                    "symlink" if member.issym() else "link" if member.islnk() else "other")
            entry = {"type": kind, "mode": member.mode}
            if kind == "file" and path in (CLOCK_MANIFEST, CLOCK_INTERPOSER):
                entry["data"] = tar.extractfile(member).read()
            members[path] = entry
    return members


def elf_dynamic(data):
    """The type, machine, defined dynamic symbols and version needs (library,
    version) of a little-endian ELF64 object, read from its section headers.
    A malformed or unsupported object raises ValueError."""
    try:
        if len(data) < 64 or data[:4] != b"\x7fELF":
            raise ValueError("not an ELF object")
        if data[4] != 2 or data[5] != 1:
            raise ValueError("not a little-endian ELF64 object")
        kind, machine = struct.unpack_from("<HH", data, 16)
        offset, = struct.unpack_from("<Q", data, 0x28)
        size, count = struct.unpack_from("<HH", data, 0x3A)
        if size != 64 or not count or offset + count * size > len(data):
            raise ValueError("no section header table")
        sections = [struct.unpack_from("<IIQQQQIIQQ", data, offset + index * size) for index in range(count)]

        def body(index):
            section = sections[index]
            if section[1] == 8:  # SHT_NOBITS
                return b""
            if section[4] + section[5] > len(data):
                raise ValueError("a section extends beyond the file")
            return data[section[4]:section[4] + section[5]]

        def text(table, index):
            end = table.find(b"\0", index)
            if index >= len(table) or end < 0:
                raise ValueError("a string index is out of range")
            return table[index:end].decode("ascii", "replace")

        dynamic = [index for index, section in enumerate(sections) if section[1] == 11]  # SHT_DYNSYM
        if len(dynamic) != 1:
            raise ValueError("no single dynamic symbol table")
        table, strings = body(dynamic[0]), body(sections[dynamic[0]][6])
        symbols = set()
        for position in range(0, len(table) - len(table) % 24, 24):
            name, info, _, index = struct.unpack_from("<IBBH", table, position)
            # A defined global or weak symbol is exported.
            if index != 0 and info >> 4 in (1, 2):
                symbols.add(text(strings, name))
        needs = []
        for number, section in enumerate(sections):
            if section[1] != 0x6ffffffe:  # SHT_GNU_verneed
                continue
            table, strings = body(number), body(section[6])
            position = 0
            for _ in range(section[7]):
                _, entries, library, auxiliary, following = struct.unpack_from("<HHIII", table, position)
                cursor = position + auxiliary
                for _ in range(entries):
                    _, _, _, name, step = struct.unpack_from("<IHHII", table, cursor)
                    needs.append((text(strings, library), text(strings, name)))
                    if not step:
                        break
                    cursor += step
                if not following:
                    break
                position += following
        return {"type": kind, "machine": machine, "symbols": symbols, "needs": needs}
    except (struct.error, IndexError) as error:
        raise ValueError("truncated ELF object: " + str(error)) from error


def clock_manifest_problem(manifest, platform):
    """Why a build manifest is not one of the clock contract, or None."""
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        return "schema"
    if set(manifest) != {"schema", "source", "toolchain", "architecture", "interposer"}:
        return "fields: " + ", ".join(sorted(manifest))
    source = manifest["source"]
    if not isinstance(source, dict) or not all(isinstance(source.get(key), str) and source[key]
                                               for key in ("repository", "tag", "commit", "tree")):
        return "source"
    if not HEX40.fullmatch(source["commit"]) or not HEX40.fullmatch(source["tree"]):
        return "source identity"
    toolchain = manifest["toolchain"]
    if not isinstance(toolchain, dict) or not all(isinstance(toolchain.get(key), str) and toolchain[key]
                                                  for key in ("compiler", "libc")):
        return "toolchain"
    if manifest["architecture"] != CLOCK_MACHINES[platform][0]:
        return "architecture " + repr(manifest["architecture"])
    interposer = manifest["interposer"]
    if not isinstance(interposer, dict) or interposer.get("path") != CLOCK_INTERPOSER:
        return "interposer path"
    if not isinstance(interposer.get("sha256"), str) or not HEX64.fullmatch(interposer["sha256"]):
        return "interposer sha256"
    return None


def clock_build_problem(manifest):
    """Why a valid manifest does not declare the upstream default build, or
    None. Only that build can instrument a Ceph daemon: the intercept-syscall
    build hangs every process that loads tcmalloc."""
    interposer = manifest["interposer"]
    if interposer.get("build") != "default":
        return "build " + repr(interposer.get("build"))
    if interposer.get("intercept_syscall") is not False:
        return "intercept_syscall " + repr(interposer.get("intercept_syscall"))
    if interposer.get("compile_flags") != "":
        return "compile_flags " + repr(interposer.get("compile_flags"))
    return None


def glibc_problem(needs):
    """Why version needs go beyond CLOCK_GLIBC_BOUND or are not glibc
    versions, or None; and the newest glibc version needed, or None."""
    newest, problems = None, set()
    for library, name in needs:
        match = GLIBC_VERSION.fullmatch(name)
        if not match:
            problems.add(library + " " + name)
            continue
        version = tuple(int(part or 0) for part in match.groups())
        newest = max(newest or version, version)
        if version[:2] > CLOCK_GLIBC_BOUND:
            problems.add(library + " " + name)
    label = None
    if newest is not None:
        label = "GLIBC_%d.%d" % newest[:2] + (".%d" % newest[2] if newest[2] else "")
    return ("needs " + ", ".join(sorted(problems)) if problems else None), label


def clock_checks(members, platform):
    """The quick checks of the clock contract on an exported filesystem: the
    checks, the versions to record, and the interposer's bytes when every
    check passed."""
    checks, versions = [], {}

    def record(name, problem, kind="quick_failure"):
        entry = {"name": name, "status": "passed" if problem is None else "failed"}
        if problem is not None:
            entry.update(detail=problem, failure_stage="quick:" + name, failure_kind=kind)
        checks.append(entry)
        return problem is None

    for name, path in (("file:manifest", CLOCK_MANIFEST), ("file:interposer", CLOCK_INTERPOSER)):
        kind = members.get(path, {}).get("type")
        record(name, None if kind == "file" else "no regular file at " + path, "missing_file")
    others = sorted(path for path, entry in members.items() if entry["type"] != "directory"
                    and (path.rsplit("/", 1)[-1].startswith("libfaketime") or path.startswith(CLOCK_ROOT + "/"))
                    and path not in (CLOCK_MANIFEST, CLOCK_INTERPOSER))
    record("interposer:single", "other files: " + ", ".join(others) if others else None)
    executables = sorted(path for path, entry in members.items()
                         if entry["type"] == "file" and entry["mode"] & 0o111 and path not in CLOCK_ENGINE_FILES
                         and not path.startswith(CLOCK_ENGINE_TREES))
    record("executables:none", "executable files: " + ", ".join(executables[:20]) if executables else None)

    data = members.get(CLOCK_MANIFEST, {}).get("data")
    manifest = None
    if data is None:
        problem = "no manifest"
    else:
        try:
            manifest = json.loads(data.decode("utf-8"))
            problem = clock_manifest_problem(manifest, platform)
        except ValueError:
            problem = "not JSON"
    valid = record("manifest", problem)
    if valid:
        versions["libfaketime"] = manifest["source"]["tag"] + " " + manifest["source"]["commit"]
        versions["interposer_sha256"] = manifest["interposer"]["sha256"]
    record("manifest:default-build", clock_build_problem(manifest) if valid else "no valid manifest")

    interposer = members.get(CLOCK_INTERPOSER, {}).get("data")
    if interposer is None:
        problem = "no interposer"
    elif not valid:
        problem = "no valid manifest"
    else:
        digest = hashlib.sha256(interposer).hexdigest()
        problem = None if digest == manifest["interposer"]["sha256"] else "sha256 " + digest
    record("hash", problem)

    elf = None
    if interposer is None:
        problem = "no interposer"
    else:
        try:
            elf = elf_dynamic(interposer)
            problem = None
            if elf["type"] != 3:  # ET_DYN
                problem = "not a shared object"
            elif elf["machine"] != CLOCK_MACHINES[platform][1]:
                problem = "machine %d" % elf["machine"]
        except ValueError as error:
            problem = str(error)
    if not record("elf", problem):
        elf = None
    record("symbol:syscall", "no ELF object" if elf is None else
           "exports syscall" if "syscall" in elf["symbols"] else None)
    if elf is None:
        record("glibc-bound", "no ELF object")
    else:
        problem, newest = glibc_problem(elf["needs"])
        if newest:
            versions["glibc_required"] = newest
        record("glibc-bound", problem)
    passed = all(entry["status"] == "passed" for entry in checks)
    return checks, versions, interposer if passed else None


def clock_quick(image, args, output):
    """The quick check of the clock helper on the files of a created, never
    started container, read through the engine. Returns the interposer's
    bytes when every check passed."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    try:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "filesystem.tar"
            # The image has no executable; the entrypoint only lets Docker
            # create the container, which is never started.
            docker("create", "--name", container, "--label", LABEL + "=quick", "--pull=never", "--network=none",
                   "--platform", image["platform"], "--entrypoint=/ceph-extension-check-never-runs",
                   image["image_id"])
            docker("export", "--output", str(archive), container, timeout=args.probe_timeout)
            members = clock_members(archive)
    finally:
        image["cleanup"] = remove_container(container)
    checks, versions, interposer = clock_checks(members, image["platform"])
    (output / "quick.log").write_text("".join(
        "CHECK\t%s\t%s%s\n" % (entry["status"], entry["name"], "\t" + entry["detail"] if "detail" in entry else "")
        for entry in checks))
    image.update(checks=checks, versions=versions, log="quick.log",
                 status="passed" if interposer is not None else "failed")
    return interposer


def clock_load_problems(measured, path=CLOCK_LOAD_PATH):
    """Why the samples of check-clock-load.py do not show the interposer
    mapped only with LD_PRELOAD and moving the public realtime clock of a
    process by the file's offset, within CLOCK_BOUND, while its
    CLOCK_MONOTONIC stays the uninstrumented clock."""
    if not isinstance(measured, dict) or measured.get("interposer") != path:
        return ["no measurement of " + path]
    samples = {sample.get("name"): sample for sample in measured.get("samples") or [] if isinstance(sample, dict)}
    problems = []

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    for name, stamp, offset in CLOCK_SAMPLES:
        sample = samples.get(name)
        if sample is None or sample.get("stamp") != stamp:
            problems.append(name + ": not measured")
            continue
        if sample.get("error") or sample.get("exit_code") != 0:
            problems.append("%s: the child failed: %s" % (name, sample.get("error") or sample.get("stderr", "")))
            continue
        clocks = [sample.get(key) for key in ("before", "child", "after")]
        if not all(isinstance(value, dict) and number(value.get("realtime")) and number(value.get("monotonic"))
                   for value in clocks):
            problems.append(name + ": malformed sample")
            continue
        before, child, after = clocks
        if child.get("loaded") is not (offset is not None):
            problems.append(name + (": the interposer is not mapped" if offset is not None
                                    else ": the interposer is mapped without LD_PRELOAD"))
        expected = offset or 0
        low, high = child["realtime"] - after["realtime"], child["realtime"] - before["realtime"]
        if low < expected - CLOCK_BOUND or high > expected + CLOCK_BOUND:
            problems.append("%s: realtime offset %.1f..%.1f s, expected %d s" % (name, low, high, expected))
        if not before["monotonic"] <= child["monotonic"] <= after["monotonic"]:
            problems.append("%s: CLOCK_MONOTONIC %.3f outside %.3f..%.3f" % (
                name, child["monotonic"], before["monotonic"], after["monotonic"]))
    return problems


def clock_load(image, target, run, interposer, timeout, output):
    """Load the checked interposer into python3 in a container of a Ceph
    image, as root without network or capability, and judge the samples."""
    label = LABEL + "=" + run
    container = "ceph-extension-check-" + run
    output.mkdir()
    result = {"reference": target["reference"], "image_id": target["image_id"], "platform": target["platform"],
              "helper_image_id": image["image_id"], "interposer_sha256": hashlib.sha256(interposer).hexdigest(),
              "status": "running"}
    try:
        source = output / "libfaketime.so.1"
        source.write_bytes(interposer)
        try:
            docker("create", "--name", container, "--label", label, "--pull=never", "--network=none",
                   "--cap-drop=ALL", "--user=0:0", "--interactive", "--platform", target["platform"],
                   "--entrypoint=python3", target["image_id"], "-I", "-", CLOCK_LOAD_PATH)
            docker("cp", str(source), container + ":" + CLOCK_LOAD_PATH)
        finally:
            source.unlink()
        try:
            completed = subprocess.run(["docker", "start", "--attach", "--interactive", container],
                                       input=EXTENSIONS["clock"]["probe"].read_text(), capture_output=True,
                                       text=True, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise CheckError("The load check timed out", "timeout") from error
        (output / "load.log").write_text(completed.stdout + completed.stderr)
        lines = completed.stdout.strip().splitlines()
        try:
            measured = json.loads(lines[-1]) if lines else None
        except ValueError:
            measured = None
        result.update(exit_code=completed.returncode, samples=(measured or {}).get("samples"),
                      python=(measured or {}).get("python"))
        problems = clock_load_problems(measured) if completed.returncode == 0 else [
            "the load script exited %d: %s" % (completed.returncode, completed.stderr.strip()[-300:])]
        result.update(problems=problems, status="failed" if problems else "passed")
        if problems:
            result["failure_kind"] = "load_failure"
    except check.CheckError as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", failure_kind="checker_failure")
    return result


def classify(output):
    """The kind of a failed tc mutation: permissions, kernel or image."""
    if "Operation not permitted" in output:
        return "permission_denied"
    if "Specified qdisc kind is unknown" in output or "TC classifier not found" in output:
        return "kernel_unsupported"
    # tc reports an option that it cannot parse as 'What is "<option>"?' or
    # 'Illegal "<option>"', before it asks the kernel.
    if "Unknown qdisc" in output or "Unknown filter" in output or "unparsable" in output or \
            'What is "' in output or 'Illegal "' in output:
        return "image_unsupported"
    return "runtime_failure"


def tc(container, *command, timeout=120):
    code, output = docker("exec", container, "tc", *command, timeout=timeout, check_exit=False)
    if code:
        raise CheckError("tc " + " ".join(command) + " failed: " + output.strip(), classify(output))
    return output


def root_qdisc(container, interface):
    """The root qdisc of an interface, from tc's JSON output."""
    qdiscs = json.loads(tc(container, "-j", "-s", "qdisc", "show", "dev", interface))
    roots = [qdisc for qdisc in qdiscs if qdisc.get("root")]
    if len(roots) != 1:
        raise CheckError("Expected one root qdisc on " + interface + ", got " + json.dumps(qdiscs))
    return roots[0]


def netem_state(qdisc):
    """The delay and jitter of an owned netem root, in milliseconds."""
    if qdisc.get("kind") != "netem" or qdisc.get("handle") != HANDLE:
        raise CheckError("The root qdisc is not the owned netem qdisc: " + json.dumps(qdisc))
    delay = qdisc.get("options", {}).get("delay", {})
    return round(delay.get("delay", 0) * 1000, 3), round(delay.get("jitter", 0) * 1000, 3)


def target_interface(addresses, address, mac):
    """The interface that carries the target's endpoint address and MAC."""
    matches = [link for link in addresses
               if link.get("address") == mac and any(a.get("local") == address for a in link.get("addr_info", []))]
    if len(matches) != 1:
        raise CheckError("Expected one interface with %s and %s, found %d" % (address, mac, len(matches)))
    return {"name": matches[0]["ifname"], "index": matches[0]["ifindex"], "mac": mac, "address": address}


def kernel(image, output):
    """Add, change and remove netem on the loopback of a disposable namespace."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"container": container}
    try:
        docker("run", "--detach", "--name", container, "--label", LABEL + "=kernel", "--pull=never", "--user=0:0",
               "--network=none", "--cap-drop=ALL", "--cap-add=NET_ADMIN", "--platform", image["platform"],
               "--entrypoint=sleep", image["image_id"], "infinity")
        result["kernel"] = docker("exec", container, "python3", "-c", KERNEL)[1].strip()
        tc(container, "qdisc", "add", "dev", "lo", "root", "handle", HANDLE, "netem", "delay", "10ms", "2ms")
        result["added"] = netem_state(root_qdisc(container, "lo"))
        tc(container, "qdisc", "change", "dev", "lo", "root", "handle", HANDLE, "netem", "delay", "20ms")
        result["changed"] = netem_state(root_qdisc(container, "lo"))
        tc(container, "qdisc", "del", "dev", "lo", "root", "handle", HANDLE)
        result["removed"] = root_qdisc(container, "lo").get("kind")
        if result["added"] != (10, 2) or result["changed"] != (20, 0) or result["removed"] == "netem":
            raise CheckError("netem did not apply as requested: " + json.dumps(result), "runtime_failure")
        result["status"] = "passed"
    except check.CheckError as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", error=result.get("error", "Could not remove " + container),
                          failure_kind=result.get("failure_kind", "checker_failure"))
        (output / "kernel.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def measure(client, address, label, output):
    code, text = docker("exec", client, "python3", "-c", CLIENT, address, str(PORT), str(SAMPLES), str(RESPONSE),
                        check_exit=False)
    with (output / "timings.log").open("a") as log:
        log.write(label + ": " + text)
    if code:
        raise CheckError("Requests to the target failed (" + label + "): " + text.strip(), "runtime_failure")
    return json.loads(text.strip().splitlines()[-1])


def delay_scenario(helper, target, run, delay, output):
    """Delay, change and restore the target's egress from a helper in its namespace."""
    label = LABEL + "=" + run
    network = "ceph-extension-check-" + run
    names = {role: network + "-" + role for role in ("target", "server", "shaper", "observer", "client")}
    names["helper_image"] = helper["image_id"]
    result = {"reference": target["reference"], "image_id": target["image_id"], "status": "running"}
    output.mkdir()
    # Helpers run as root, as the contract says, whatever the image's USER.
    common = ["--detach", "--label", label, "--pull=never", "--user=0:0", "--platform", helper["platform"]]
    try:
        docker("network", "create", "--internal", "--label", label, network)
        docker("run", "--detach", "--label", label, "--pull=never", "--platform", target["platform"], "--name", names["target"],
               "--network", network, "--entrypoint=sleep", target["image_id"], "infinity")
        inspect = json.loads(docker("container", "inspect", names["target"])[1])[0]
        endpoint = inspect["NetworkSettings"]["Networks"][network]
        result["sandbox_id"] = inspect["NetworkSettings"]["SandboxID"]
        shared = "container:" + names["target"]
        docker("run", *common, "--name", names["server"], "--network", shared, "--cap-drop=ALL",
               "--entrypoint=python3", helper["image_id"], "-c", SERVER)
        docker("run", *common, "--name", names["shaper"], "--network", shared, "--cap-drop=ALL",
               "--cap-add=NET_ADMIN", "--entrypoint=sleep", helper["image_id"], "infinity")
        docker("run", *common, "--name", names["client"], "--network", network, "--cap-drop=ALL",
               "--entrypoint=sleep", helper["image_id"], "infinity")
        namespaces = {docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip()
                      for role in ("server", "shaper")}
        if len(namespaces) != 1:
            raise CheckError("The helpers did not join one namespace: " + ", ".join(sorted(namespaces)))
        addresses = json.loads(docker("exec", names["shaper"], "ip", "-j", "address", "show")[1])
        interface = target_interface(addresses, endpoint["IPAddress"], endpoint["MacAddress"])
        result["interface"] = interface
        result["before"] = root_qdisc(names["shaper"], interface["name"]).get("kind")
        if result["before"] == "netem":
            raise CheckError("The new target already has a netem root qdisc")
        code, text = docker("exec", names["client"], "python3", "-c", READY, interface["address"], str(PORT),
                            check_exit=False)
        if code:
            raise CheckError("The server in the target's namespace did not answer: " + text.strip(), "runtime_failure")
        result["baseline"] = measure(names["client"], interface["address"], "baseline", output)
        tc(names["shaper"], "qdisc", "add", "dev", interface["name"], "root", "handle", HANDLE,
           "netem", "delay", "%dms" % delay)
        result["applied"] = netem_state(root_qdisc(names["shaper"], interface["name"]))
        result["delayed"] = measure(names["client"], interface["address"], "delayed", output)
        counters = root_qdisc(names["shaper"], interface["name"])
        result["counters"] = {key: counters.get(key) for key in ("packets", "bytes", "drops")}
        tc(names["shaper"], "qdisc", "change", "dev", interface["name"], "root", "handle", HANDLE,
           "netem", "delay", "%dms" % (delay // 2), "%dms" % (delay // 10))
        result["changed"] = netem_state(root_qdisc(names["shaper"], interface["name"]))
        # Removing the helper does not remove the qdisc from the live namespace.
        docker("rm", "--force", names["shaper"])
        docker("run", *common, "--name", names["observer"], "--network", shared, "--cap-drop=ALL",
               "--cap-add=NET_ADMIN", "--entrypoint=sleep", helper["image_id"], "infinity")
        result["after_helper_exit"] = netem_state(root_qdisc(names["observer"], interface["name"]))
        tc(names["observer"], "qdisc", "del", "dev", interface["name"], "root", "handle", HANDLE)
        result["after_restore"] = root_qdisc(names["observer"], interface["name"]).get("kind")
        result["restored"] = measure(names["client"], interface["address"], "restored", output)
        result["restart"] = restart(names, interface, delay, common)
        problems = []
        if result["applied"] != (delay, 0):
            problems.append("applied delay %r" % (result["applied"],))
        if result["delayed"]["median_ms"] < delay:
            problems.append("median %.1f ms under a %d ms delay" % (result["delayed"]["median_ms"], delay))
        if not result["counters"]["packets"]:
            problems.append("no packets counted by netem")
        if result["changed"] != (delay // 2, delay // 10):
            problems.append("changed delay %r" % (result["changed"],))
        if result["after_helper_exit"] != result["changed"]:
            problems.append("the qdisc changed when the helper exited")
        if result["after_restore"] != result["before"]:
            problems.append("root qdisc %s after removal, %s before" % (result["after_restore"], result["before"]))
        if result["restored"]["median_ms"] >= delay / 4:
            problems.append("median %.1f ms after removal" % result["restored"]["median_ms"])
        restarted = result["restart"]
        if restarted["sandbox_id"] == result["sandbox_id"]:
            problems.append("the restarted target kept its network sandbox")
        if restarted["old_namespace_interfaces"]:
            problems.append("the old namespace still has the target's interface after the restart")
        if restarted["new_root"] != result["before"]:
            problems.append("root qdisc %s in the restarted target, %s before" % (restarted["new_root"], result["before"]))
        if problems:
            raise CheckError("; ".join(problems), "runtime_failure")
        result["status"] = "passed"
    except (check.CheckError, KeyError, ValueError) as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def restart(names, interface, delay, common):
    """Restart the delayed target: Docker gives it a new namespace without the
    delay, and a helper that stays in the old one loses the interface."""
    tc(names["observer"], "qdisc", "add", "dev", interface["name"], "root", "handle", HANDLE,
       "netem", "delay", "%dms" % delay)
    docker("restart", "-t", "1", names["target"])
    inspect = json.loads(docker("container", "inspect", names["target"])[1])[0]
    old = json.loads(docker("exec", names["observer"], "ip", "-j", "address", "show")[1])
    fresh = names["target"] + "-fresh"
    docker("run", *common, "--name", fresh, "--network", "container:" + names["target"], "--cap-drop=ALL",
           "--entrypoint=sleep", names["helper_image"], "infinity")
    return {"sandbox_id": inspect["NetworkSettings"]["SandboxID"],
            "old_namespace_interfaces": [link["ifname"] for link in old
                                         if link.get("address") == interface["mac"]],
            "new_root": root_qdisc(fresh, interface["name"]).get("kind")}


class Pairs(list):
    """A JSON object as its (key, value) pairs in order. tc prints one u32
    key per repeated "match" member, which a dict would reduce to the last."""

    def get(self, key, default=None):
        for name, value in self:
            if name == key:
                return value
        return default

    def every(self, key):
        return [value for name, value in self if name == key]


def u32_keys(family, peer, port, match="dport"):
    """The keys that tc prints for a destination, TCP and port selector, in
    order: (offset, value, mask, offmask). tc packs each match into a
    word-aligned key, so an IPv6 next header and destination port appear at
    offsets 4 and 40, not 6 and 42; a source port shares the destination
    port's word in its upper half, and the SYN bit of a "setup" leaf the word
    of the TCP flags byte. Every offset assumes TCP directly after a base IP
    header."""
    if family == 4:
        keys = [(16, int(ipaddress.IPv4Address(peer)), 0xffffffff), (8, 0x00060000, 0x00ff0000)]
        tcp = 20
    else:
        address = int(ipaddress.IPv6Address(peer))
        keys = [(24 + 4 * index, (address >> (96 - 32 * index)) & 0xffffffff, 0xffffffff) for index in range(4)]
        keys.append((4, 0x00000600, 0x0000ff00))
        tcp = 40
    if match == "sport":
        keys.append((tcp, port << 16, 0xffff0000))
    else:
        keys.append((tcp, port, 0x0000ffff))
    if match == "setup":
        flags = tcp + TCP_FLAGS
        shift = 8 * (3 - flags % 4)
        keys.append((flags - flags % 4, TCP_SYN << shift, TCP_SYN << shift))
    return [{"off": off, "value": "%08x" % value, "mask": "%08x" % mask, "offmask": ""} for off, value, mask in keys]


def leaf_spec(leaf):
    """A profile leaf as (family, role, port, match)."""
    family, role, port, *rest = leaf
    match = rest[0] if rest else "dport"
    if match not in MATCHES:
        raise ValueError("unknown selector match %r" % match)
    return family, role, port, match


def layout(profile):
    """The owned filters of a profile (a name, or its (family, role, port)
    leaves), laid out as modules lay them out: one
    preference per family, IPv4 first, from preference 10 and u32 table 800:,
    and one key node per leaf in the profile's order. A u32 filter has one
    protocol, so the families cannot share a preference, and the kernel
    numbers the u32 tables of one qdisc in the order that their preferences
    are created."""
    leaves, group = [], 0
    spec = [leaf_spec(leaf) for leaf in (SELECTORS[profile] if isinstance(profile, str) else profile)]
    for family, protocol in ((4, "ip"), (6, "ipv6")):
        selected = [(role, port, match) for leaf_family, role, port, match in spec if leaf_family == family]
        for node, (role, port, match) in enumerate(selected, 1):
            table = "%x:" % (0x800 + group)
            leaves.append({"family": family, "role": role, "port": port, "match": match, "protocol": protocol,
                           "pref": 10 + group, "table": table, "handle": "%s:%x" % (table, node)})
        if selected:
            group += 1
    return leaves


def path_name(role, family, port):
    return "%s ipv%d %d" % (role, family, port)


def reverse_name(role, family, port):
    """A connection from a peer to a server in the target's namespace."""
    return "%s to target ipv%d %d" % (role, family, port)


def selector_leaves(raw, leaves):
    """The owned selectors of a filter dump, checked against the requested
    leaves, each with its peer address. Each owned preference may also hold
    its chain and u32 table entries; anything else is foreign state."""
    tables = {(leaf["protocol"], leaf["pref"]): leaf["table"] for leaf in leaves}
    found = {}
    for entry in json.loads(raw, object_pairs_hook=Pairs):
        group = (entry.get("protocol"), entry.get("pref"))
        if entry.get("kind") != "u32" or entry.get("parent") != ROOT or group not in tables:
            raise CheckError("A filter that the check does not own: " + json.dumps(entry), "runtime_failure")
        options = entry.get("options")
        if options is None:
            continue
        handle = options.get("fh", "")
        if handle.endswith(":"):
            if handle != tables[group]:
                raise CheckError("Preference %s has the u32 table %s, not %s" % (group[1], handle, tables[group]),
                                 "runtime_failure")
            continue
        matching = [leaf for leaf in leaves if (leaf["protocol"], leaf["pref"], leaf["handle"]) == group + (handle,)]
        if not matching:
            raise CheckError("A selector leaf that the check did not add: " + json.dumps(entry), "runtime_failure")
        if handle in found:
            raise CheckError("The selector leaf %s appears twice" % handle, "runtime_failure")
        leaf = matching[0]
        keys = []
        for match in options.every("match"):
            try:
                keys.append({"off": match.get("off"), "value": "%08x" % int(match.get("value"), 16),
                             "mask": "%08x" % int(match.get("mask"), 16), "offmask": match.get("offmask")})
            except (TypeError, ValueError) as error:
                raise CheckError("A u32 key that cannot be read: " + json.dumps(match), "runtime_failure") from error
        expected = u32_keys(leaf["family"], leaf["peer"], leaf["port"], leaf.get("match", "dport"))
        problems = []
        if options.get("flowid") != BAND:
            problems.append("flowid %s" % options.get("flowid"))
        if keys != expected:
            problems.append("keys %s, requested %s" % (json.dumps(keys), json.dumps(expected)))
        if problems:
            raise CheckError("The selector %s is not the requested one: %s" % (handle, "; ".join(problems)),
                             "runtime_failure")
        found[handle] = {"handle": handle, "protocol": group[0], "pref": group[1], "flowid": options.get("flowid"),
                         "keys": keys}
    missing = [leaf["handle"] for leaf in leaves if leaf["handle"] not in found]
    if missing:
        raise CheckError("Expected %d selector leaves, missing %s" % (len(leaves), ", ".join(missing)),
                         "runtime_failure")
    return [found[leaf["handle"]] for leaf in leaves]


def remaining_filters(entries, leaves):
    """What the owned preferences hold after their leaves were removed:
    nothing, or chain and u32 table entries. A leaf or another filter is
    foreign state. Returns each preference that still has entries."""
    owned = {(leaf["protocol"], leaf["pref"]) for leaf in leaves}
    kept = []
    for entry in entries:
        options = entry.get("options")
        group = (entry.get("protocol"), entry.get("pref"))
        if entry.get("kind") != "u32" or entry.get("parent") != ROOT or group not in owned or \
                (options is not None and not options.get("fh", "").endswith(":")):
            raise CheckError("A filter remains after the leaves were removed: " + json.dumps(entry), "runtime_failure")
        if group not in kept:
            kept.append(group)
    return kept


def selector_qdiscs(raw):
    """The owned prio root and netem child of a qdisc dump, with counters."""
    root = child = None
    for qdisc in json.loads(raw):
        if qdisc.get("root"):
            root = qdisc
        elif qdisc.get("handle") == CHILD:
            child = qdisc
    options = (root or {}).get("options", {})
    if (root or {}).get("kind") != "prio" or root.get("handle") != ROOT or options.get("bands") != 3 \
            or options.get("priomap") != [0] * 16:
        raise CheckError("The root qdisc is not the owned prio qdisc: " + json.dumps(root), "runtime_failure")
    if (child or {}).get("kind") != "netem" or child.get("parent") != BAND:
        raise CheckError("The owned netem child is missing: " + json.dumps(child), "runtime_failure")
    options = child.get("options", {})
    delay = options.get("delay", {})
    faults, gap = netem_faults(options)
    return {"delay_ms": round(delay.get("delay", 0) * 1000, 3), "jitter_ms": round(delay.get("jitter", 0) * 1000, 3),
            "loss": options.get("loss-random"), "rate_bit": netem_rate(options), "limit": options.get("limit"),
            "faults": faults, "gap": gap, "requeues": child.get("requeues"),
            "counters": {key: child.get(key) for key in ("packets", "bytes", "drops", "backlog", "qlen")}}


def netem_faults(options):
    """netem's reorder, duplicate and corrupt members in percent, and its
    reorder gap. tc prints each member as an object with the probability
    under the member's own name and a correlation, both fractions, and no
    member without the fault. A member that is not such an object is not
    netem's and reads as no fault; a missing or unreadable correlation reads
    as None, which no request matches."""
    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    faults = {}
    for name in FAULTS:
        member = options.get(name)
        if not isinstance(member, dict) or not number(member.get(name)):
            faults[name] = None
            continue
        correlation = member.get("correlation")
        faults[name] = {"percent": round(member[name] * 100, 6),
                        "correlation": round(correlation * 100, 6) if number(correlation) else None}
    gap = options.get("gap")
    return faults, gap if isinstance(gap, int) and not isinstance(gap, bool) else None


def netem_rate(options):
    """netem's rate in bit/s: tc prints it as an object with bytes per
    second. Other qdiscs, such as tbf, print a plain number under the same
    key; it is not netem's rate, and reads as zero, as does no rate."""
    rate = options.get("rate")
    if not isinstance(rate, dict) or not isinstance(rate.get("rate"), int):
        return 0
    return rate["rate"] * 8


def requests(container, host, port, count, timeout, label, output):
    code, text = docker("exec", container, "python3", "-c", SELECT_CLIENT, host, str(port), str(count), str(RESPONSE),
                        str(timeout), check_exit=False, timeout=count * timeout + 60)
    with (output / "timings.log").open("a") as log:
        log.write(label + ": " + text)
    if code:
        raise CheckError("The request client failed (" + label + "): " + text.strip(), "runtime_failure")
    return json.loads(text.strip().splitlines()[-1])


def drained(shaper, interface):
    """Waits until the owned child holds no packet, within DRAIN_BUDGET. A
    completed read does not show that the qdisc is empty, and an empty queue
    observed after the deadline does not show that it drained in time. Every
    read gets only what remains of the budget."""
    started = time.monotonic()
    deadline = started + DRAIN_BUDGET
    counters, reason = None, "budget_exhausted"
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            raw = tc(shaper, "-j", "-s", "qdisc", "show", "dev", interface, timeout=remaining)
        except CheckError as error:
            if error.kind != "timeout":
                raise
            reason = "read_timeout"
            break
        observed = time.monotonic()
        counters = selector_qdiscs(raw)["counters"]
        if observed > deadline:
            reason = "observed_after_deadline"
            break
        if counters["backlog"] == 0 and counters["qlen"] == 0:
            return {"status": "drained", "elapsed_ms": round((observed - started) * 1000, 1), "counters": counters}
        time.sleep(max(0.0, min(DRAIN_POLL, deadline - time.monotonic())))
    # The last counters read, if any; an unobserved queue is not empty.
    return {"status": "drain_pending", "reason": reason,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1), "counters": counters}


def apply_loss(shaper, device, drain):
    """Changes the owned child to 100% loss, only after it drained in time."""
    if drain["status"] != "drained":
        raise CheckError("The owned child did not drain within %.1f s (%s)" % (DRAIN_BUDGET, drain.get("reason")),
                         "runtime_failure")
    tc(shaper, "qdisc", "change", "dev", device, "parent", BAND, "handle", CHILD, "netem", "loss", "100%")


def install_hierarchy(shaper, device, leaves, delay, netem=None):
    """The owned root and child, then each leaf. Until a leaf exists, every
    packet takes the unshaped band."""
    install_root(shaper, device, delay, netem)
    install_leaves(shaper, device, leaves)


def install_root(shaper, device, delay, netem=None):
    """The owned prio root and its netem child, with a delay, or with the
    netem options given."""
    tc(shaper, "qdisc", "add", "dev", device, "root", "handle", ROOT, "prio", "bands", "3", "priomap", *["0"] * 16)
    tc(shaper, "qdisc", "add", "dev", device, "parent", BAND, "handle", CHILD, "netem",
       *(netem if netem is not None else ["delay", "%dms" % delay]))


def install_leaves(shaper, device, leaves):
    for leaf in leaves:
        match = "ip" if leaf["family"] == 4 else "ip6"
        kind = leaf.get("match", "dport")
        keys = ["match", match, "dst", "%s/%d" % (leaf["peer"], 32 if leaf["family"] == 4 else 128),
                "match", match, "protocol", "6", "0xff",
                "match", match, "sport" if kind == "sport" else "dport", str(leaf["port"]), "0xffff"]
        if kind == "setup":
            keys += ["match", "u8", "0x%02x" % TCP_SYN, "0x%02x" % TCP_SYN,
                     "at", str((20 if leaf["family"] == 4 else 40) + TCP_FLAGS)]
        tc(shaper, "filter", "add", "dev", device, "protocol", leaf["protocol"], "parent", ROOT,
           "pref", str(leaf["pref"]), "handle", leaf["handle"], "u32", *keys, "flowid", BAND)


def remove_hierarchy(shaper, device, leaves):
    """The selection stops first, leaf by leaf in reverse order, then the
    owned qdiscs go. Removing the last leaf of a preference can remove its
    whole chain; only a preference whose table outlived its leaves is
    removed as a whole. Returns those preferences."""
    for leaf in reversed(leaves):
        tc(shaper, "filter", "del", "dev", device, "parent", ROOT, "protocol", leaf["protocol"],
           "pref", str(leaf["pref"]), "handle", leaf["handle"], "u32")
    remaining = remaining_filters(json.loads(tc(shaper, "-j", "filter", "show", "dev", device),
                                             object_pairs_hook=Pairs), leaves)
    for protocol, pref in remaining:
        tc(shaper, "filter", "del", "dev", device, "parent", ROOT, "protocol", protocol, "pref", str(pref))
    tc(shaper, "qdisc", "del", "dev", device, "root", "handle", ROOT)
    return [pref for _, pref in remaining]


def selector_scenario(helper, target, run, profile, delay, output):
    """Delay, then drop, only the selected peers, families and ports of the
    target's egress, and keep every other path unaffected. Then check that
    the owned hierarchy delays nothing before its leaves, outlives a helper
    that exits, is refused with foreign state under it, is removed leaf
    first, and ends with the target's namespace."""
    leaves = layout(profile)
    label = LABEL + "=" + run
    network = "ceph-extension-check-" + run
    roles = ("target", "shaper", "driver", "observer", "fresh") + PEERS
    names = {role: network + "-" + role for role in roles}
    result = {"profile": profile, "reference": target["reference"], "image_id": target["image_id"], "status": "running"}
    established = {}
    output.mkdir()
    common = ["--detach", "--label", label, "--pull=never", "--user=0:0", "--platform", helper["platform"]]
    servers = ["--entrypoint=python3", helper["image_id"], "-c", PEER_SERVER]
    try:
        docker("network", "create", "--internal", "--ipv6", "--label", label, network)
        docker("run", "--detach", "--label", label, "--pull=never", "--platform", target["platform"], "--name", names["target"],
               "--network", network, "--entrypoint=sleep", target["image_id"], "infinity")
        shared = "container:" + names["target"]
        docker("run", *common, "--name", names["shaper"], "--network", shared, "--cap-drop=ALL",
               "--cap-add=NET_ADMIN", "--entrypoint=sleep", helper["image_id"], "infinity")
        docker("run", *common, "--name", names["driver"], "--network", shared, "--cap-drop=ALL", *servers,
               str(REVERSE_PORT), str(SELECTED_PORT), str(OTHER_PORT))
        for peer in PEERS:
            docker("run", *common, "--name", names[peer], "--network", network, "--cap-drop=ALL", *servers,
                   str(SELECTED_PORT), str(OTHER_PORT))
        endpoints = {}
        for role in ("target",) + PEERS:
            inspect = json.loads(docker("container", "inspect", names[role])[1])[0]
            endpoint = inspect["NetworkSettings"]["Networks"][network]
            endpoints[role] = {4: endpoint["IPAddress"], 6: endpoint["GlobalIPv6Address"], "mac": endpoint["MacAddress"],
                               "sandbox_id": inspect["NetworkSettings"]["SandboxID"]}
            if not endpoints[role][4] or not endpoints[role][6]:
                raise CheckError("The network gave %s no IPv4 or no IPv6 address" % role, "runtime_failure")
        result["sandbox_id"] = endpoints["target"]["sandbox_id"]
        namespaces = {docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip() for role in ("shaper", "driver")}
        if len(namespaces) != 1:
            raise CheckError("The helpers did not join one namespace: " + ", ".join(sorted(namespaces)))
        addresses = json.loads(docker("exec", names["shaper"], "ip", "-j", "address", "show")[1])
        interface = target_interface(addresses, endpoints["target"][leaves[0]["family"]], endpoints["target"]["mac"])
        device = interface["name"]
        for leaf in leaves:
            leaf["peer"] = endpoints[leaf["role"]][leaf["family"]]
        result.update(interface=interface, selected=[{key: leaf[key] for key in ("family", "role", "peer", "port", "match",
                                                                                  "protocol", "pref", "handle")}
                                                     for leaf in leaves])
        # A "sport" leaf selects what the target's server sends back to a
        # peer that connected to it; every other leaf selects connections
        # that the target opens to the peer.
        selected = {}
        for leaf in leaves:
            if leaf["match"] == "sport":
                selected[reverse_name(leaf["role"], leaf["family"], leaf["port"])] = (
                    names[leaf["role"]], endpoints["target"][leaf["family"]], leaf["port"])
            else:
                selected[path_name(leaf["role"], leaf["family"], leaf["port"])] = (names["driver"], leaf["peer"], leaf["port"])
        # Every other peer, family and port in both directions are controls:
        # connections from the target to each peer, and from each peer to
        # the target's servers.
        controls = {path_name(role, family, port): (names["driver"], endpoints[role][family], port)
                    for role in PEERS for family in (4, 6) for port in (SELECTED_PORT, OTHER_PORT)
                    if path_name(role, family, port) not in selected}
        controls.update({reverse_name(role, family, port): (names[role], endpoints["target"][family], port)
                         for role in PEERS for family in (4, 6) for port in (SELECTED_PORT, OTHER_PORT, REVERSE_PORT)
                         if reverse_name(role, family, port) not in selected})
        for name, (client, host, port) in list(selected.items()) + list(controls.items()):
            code, text = docker("exec", client, "python3", "-c", READY, host, str(port), check_exit=False)
            if code:
                raise CheckError("No answer on the %s path: %s" % (name, text.strip()), "runtime_failure")

        def measure_paths(paths, phase, count=CONTROL_SAMPLES, timeout=10):
            return {name: requests(client, host, port, count, timeout, phase + " " + name, output)
                    for name, (client, host, port) in paths.items()}

        def qdiscs(helper_name):
            return selector_qdiscs(tc(names[helper_name], "-j", "-s", "qdisc", "show", "dev", device))

        result["root_before"] = root_qdisc(names["shaper"], device)
        result["baseline"] = measure_paths(selected, "baseline", SELECTOR_SAMPLES)
        # A "setup" leaf selects only connection setup: a connection that the
        # target opened on its path before the leaf exists must keep its
        # requests fast under the delay and answered under the loss.
        for leaf in leaves:
            if leaf["match"] == "setup":
                name = path_name(leaf["role"], leaf["family"], leaf["port"])
                established[name] = Persistent(names["driver"], leaf["peer"], leaf["port"], name, output)
        result["established_baseline"] = {name: client.measure(SELECTOR_SAMPLES, 10, "baseline")
                                          for name, client in established.items()}
        # The root and its child alone select nothing: an apply that stops
        # before its leaves delays no packet.
        install_root(names["shaper"], device, delay)
        result["partial"] = measure_paths(selected, "partial")
        result["after_partial"] = qdiscs("shaper")
        install_leaves(names["shaper"], device, leaves)
        # Without a parent, tc prints each entry's parent, protocol and
        # preference, and every egress filter of the device.
        raw = tc(names["shaper"], "-j", "filter", "show", "dev", device)
        (output / "filter.json").write_text(raw)
        result["selectors"] = selector_leaves(raw, leaves)
        result["applied"] = qdiscs("shaper")
        # Controls run before selected traffic, so the child must count none.
        result["controls_delayed"] = measure_paths(controls, "delayed")
        result["after_controls"] = qdiscs("shaper")
        result["delayed"] = measure_paths(selected, "delayed", SELECTOR_SAMPLES)
        result["established_delayed"] = {name: client.measure(SELECTOR_SAMPLES, 10, "delayed")
                                         for name, client in established.items()}
        result["after_delayed"] = qdiscs("shaper")
        result["drain"] = drained(names["shaper"], device)
        apply_loss(names["shaper"], device, result["drain"])
        result["lost"] = measure_paths(selected, "loss", 1, LOSS_TIMEOUT)
        result["controls_lost"] = measure_paths(controls, "loss")
        result["established_lost"] = {name: client.measure(CONTROL_SAMPLES, 10, "loss")
                                      for name, client in established.items()}
        for client in established.values():
            client.close()
        result["after_loss"] = qdiscs("shaper")
        # A filter that another owner adds under the root is foreign state:
        # the readback refuses it, and accepts the hierarchy again once that
        # owner removed it.
        tc(names["shaper"], "filter", "add", "dev", device, "protocol", "ip", "parent", ROOT, "pref", str(FOREIGN_PREF),
           "u32", "match", "ip", "dst", "192.0.2.1/32", "flowid", ROOT + "1")
        result["foreign"] = {"refused": None}
        try:
            selector_leaves(tc(names["shaper"], "-j", "filter", "show", "dev", device), leaves)
        except CheckError as error:
            result["foreign"]["refused"] = str(error)
        tc(names["shaper"], "filter", "del", "dev", device, "parent", ROOT, "protocol", "ip", "pref", str(FOREIGN_PREF))
        result["foreign"]["after_removal"] = len(selector_leaves(tc(names["shaper"], "-j", "filter", "show", "dev",
                                                                    device), leaves))
        # Removing the helper does not remove the hierarchy from the live
        # namespace: a new helper finds every leaf and the child.
        docker("rm", "--force", names["shaper"])
        docker("run", *common, "--name", names["observer"], "--network", shared, "--cap-drop=ALL",
               "--cap-add=NET_ADMIN", "--entrypoint=sleep", helper["image_id"], "infinity")
        result["after_helper_exit"] = {
            "selectors": len(selector_leaves(tc(names["observer"], "-j", "filter", "show", "dev", device), leaves)),
            "loss": qdiscs("observer")["loss"]}
        result["removed_preferences"] = remove_hierarchy(names["observer"], device, leaves)
        result["root_after"] = root_qdisc(names["observer"], device)
        result["filters_after"] = json.loads(tc(names["observer"], "-j", "filter", "show", "dev", device))
        result["restored"] = measure_paths(selected, "restored", SELECTOR_SAMPLES)
        # The whole hierarchy again, then a restart: Docker gives the target
        # a new namespace without it, and the old helper loses the interface.
        install_hierarchy(names["observer"], device, leaves, delay)
        selector_leaves(tc(names["observer"], "-j", "filter", "show", "dev", device), leaves)
        docker("restart", "-t", "1", names["target"])
        inspect = json.loads(docker("container", "inspect", names["target"])[1])[0]
        old = json.loads(docker("exec", names["observer"], "ip", "-j", "address", "show")[1])
        docker("run", *common, "--name", names["fresh"], "--network", shared, "--cap-drop=ALL",
               "--entrypoint=sleep", helper["image_id"], "infinity")
        result["restart"] = {
            "sandbox_id": inspect["NetworkSettings"]["SandboxID"],
            "old_namespace_interfaces": [link["ifname"] for link in old if link.get("address") == interface["mac"]],
            "new_root": root_qdisc(names["fresh"], device).get("kind"),
            "new_filters": json.loads(tc(names["fresh"], "-j", "filter", "show", "dev", device))}
        problems = selector_problems(result, delay)
        if problems:
            raise CheckError("; ".join(problems), "runtime_failure")
        result["status"] = "passed"
    except (check.CheckError, KeyError, ValueError) as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        for client in established.values():
            client.close()
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


class Persistent:
    """One PERSISTENT_CLIENT connection, opened from a container and kept
    until close: each measure times requests on that same connection."""

    def __init__(self, container, host, port, name, output):
        self.name, self.output = name, output
        self.process = subprocess.Popen(["docker", "exec", "-i", container, "python3", "-c", PERSISTENT_CLIENT,
                                         host, str(port), str(RESPONSE)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        line = self._line(30, "connect")
        if not json.loads(line).get("connected"):
            raise CheckError("The established connection on %s did not open: %s" % (name, line), "runtime_failure")

    def _line(self, timeout, label):
        ready = select.select([self.process.stdout], [], [], timeout)[0]
        line = self.process.stdout.readline() if ready else ""
        with (self.output / "timings.log").open("a") as log:
            log.write("established %s %s: %s" % (label, self.name, line or "no answer\n"))
        if not line:
            raise CheckError("The established connection on %s gave no answer (%s)" % (self.name, label),
                             "runtime_failure")
        return line

    def measure(self, count, timeout, label):
        self.process.stdin.write("%d %s\n" % (count, timeout))
        self.process.stdin.flush()
        return json.loads(self._line(count * timeout + 30, label))

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()


def selector_problems(result, delay):
    """What a selector scenario's observations do not show."""
    problems = []
    fast = delay / 4

    def median(observation):
        return observation["median_ms"] if observation["answered"] == observation["count"] else None

    # Every "setup" leaf needs its established connection in every phase:
    # a missing phase or path is missing evidence, not a pass.
    established = [path_name(leaf["role"], leaf["family"], leaf["port"])
                   for leaf in result["selected"] if leaf.get("match") == "setup"]
    for phase in ("established_baseline", "established_delayed", "established_lost"):
        observed = result.get(phase)
        if established and not isinstance(observed, dict):
            problems.append("no %s observations of the established connections" % phase)
            continue
        for name in established:
            if name not in observed:
                problems.append("%s: no observation of the established connection on %s" % (phase, name))
    for phase in ("baseline", "partial", "restored", "controls_delayed", "controls_lost",
                  "established_baseline", "established_delayed", "established_lost"):
        for name, observation in (result.get(phase) or {}).items():
            value = median(observation)
            if value is None or value >= fast:
                problems.append("%s %s: %s" % (phase, name, json.dumps(observation)))
    if result["after_partial"]["counters"]["packets"] != 0:
        problems.append("the child counted %r packets before any leaf" % result["after_partial"]["counters"]["packets"])
    if result["applied"]["delay_ms"] != delay:
        problems.append("applied delay %r" % result["applied"]["delay_ms"])
    if result["after_controls"]["counters"]["packets"] != 0:
        problems.append("the child counted %r packets of control traffic" % result["after_controls"]["counters"]["packets"])
    for name, observation in result["delayed"].items():
        value = median(observation)
        if value is None or value < delay:
            problems.append("selected path %s delayed: %s" % (name, json.dumps(observation)))
    if not result["after_delayed"]["counters"]["packets"]:
        problems.append("the child counted no selected packets")
    for name, observation in result["lost"].items():
        if observation["outcomes"] != ["timeout"]:
            problems.append("selected path %s under loss: %s" % (name, json.dumps(observation)))
    if not result["after_loss"]["counters"]["drops"]:
        problems.append("the child dropped nothing under loss")
    foreign = result["foreign"]
    if not foreign.get("refused") or foreign.get("after_removal") != len(result["selected"]):
        problems.append("foreign filter state: " + json.dumps(foreign))
    after_exit = result["after_helper_exit"]
    if after_exit["selectors"] != len(result["selected"]) or (after_exit["loss"] or {}).get("loss") != 1:
        problems.append("the hierarchy changed when the helper exited: " + json.dumps(after_exit))
    before, after = result["root_before"], result["root_after"]
    if (after.get("kind"), after.get("handle")) != (before.get("kind"), before.get("handle")):
        problems.append("root qdisc %s %s after removal, %s %s before" % (after.get("kind"), after.get("handle"),
                                                                         before.get("kind"), before.get("handle")))
    if result["filters_after"]:
        problems.append("filters remain: " + json.dumps(result["filters_after"]))
    restarted = result["restart"]
    if restarted["sandbox_id"] == result["sandbox_id"]:
        problems.append("the restarted target kept its network sandbox")
    if restarted["old_namespace_interfaces"]:
        problems.append("the old namespace still has the target's interface after the restart")
    if restarted["new_root"] != before.get("kind") or restarted["new_filters"]:
        problems.append("the restarted target has root %s and filters %s" % (restarted["new_root"],
                                                                            json.dumps(restarted["new_filters"])))
    return problems


def rate_options(rate_bit, limit, delay_ms=0):
    """netem's options for a rate in bit/s and a queue limit in packets."""
    options = ["delay", "%dms" % delay_ms] if delay_ms else []
    return options + ["rate", "%dbit" % rate_bit, "limit", str(limit)]


RATE_PROBE = ("qdisc", "add", "dev", "lo", "root", "handle", RATE_HANDLE, "netem") + \
    tuple(rate_options(RATE_PROBE_BIT, RATE_PROBE_LIMIT))


def rate_parser(image, output):
    """Whether the image's tc parses netem's rate and limit: with no
    capability, the kernel refuses the request, and a tc that cannot parse
    them fails before it asks. This depends on the image alone."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"container": container, "command": ["tc", *RATE_PROBE]}
    try:
        docker("run", "--detach", "--name", container, "--label", LABEL + "=rate-parser", "--pull=never",
               "--user=0:0", "--network=none", "--cap-drop=ALL", "--platform", image["platform"],
               "--entrypoint=sleep", image["image_id"], "infinity")
        code, text = docker("exec", container, "tc", *RATE_PROBE, check_exit=False)
        result.update(exit_code=code, output=text.strip())
        if code == 0:
            raise CheckError("tc changed the loopback without NET_ADMIN", "checker_failure")
        if "Operation not permitted" not in text:
            kind = classify(text)
            raise CheckError("tc did not parse netem's rate and limit: " + text.strip(),
                             "image_unsupported" if kind == "image_unsupported" else "runtime_failure")
        result["status"] = "passed"
    except check.CheckError as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", error=result.get("error", "Could not remove " + container),
                          failure_kind=result.get("failure_kind", "checker_failure"))
        (output / "rate-parser.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def netem_rate_state(qdisc, handle):
    """The rate, queue limit and delay of an owned netem root."""
    if qdisc.get("kind") != "netem" or qdisc.get("handle") != handle:
        raise CheckError("The root qdisc is not the owned netem qdisc: " + json.dumps(qdisc), "runtime_failure")
    options = qdisc.get("options", {})
    return {"rate_bit": netem_rate(options), "limit": options.get("limit"),
            "delay_ms": round(options.get("delay", {}).get("delay", 0) * 1000, 3)}


def rate_kernel(image, output):
    """Add netem's rate and limit on the loopback of a disposable namespace,
    compose them with a delay, read both back from tc's JSON and remove the
    owned handle. tc parsed them already, so a kernel that does not keep them
    is kernel_unsupported."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"container": container}
    expected = {"rate_bit": RATE_PROBE_BIT, "limit": RATE_PROBE_LIMIT}
    try:
        docker("run", "--detach", "--name", container, "--label", LABEL + "=rate-kernel", "--pull=never",
               "--user=0:0", "--network=none", "--cap-drop=ALL", "--cap-add=NET_ADMIN", "--platform", image["platform"],
               "--entrypoint=sleep", image["image_id"], "infinity")
        result["before"] = root_qdisc(container, "lo").get("kind")
        tc(container, *RATE_PROBE)
        result["added"] = netem_rate_state(root_qdisc(container, "lo"), RATE_HANDLE)
        tc(container, "qdisc", "change", "dev", "lo", "root", "handle", RATE_HANDLE, "netem",
           *rate_options(RATE_PROBE_BIT, RATE_PROBE_LIMIT, 10))
        result["composed"] = netem_rate_state(root_qdisc(container, "lo"), RATE_HANDLE)
        tc(container, "qdisc", "del", "dev", "lo", "root", "handle", RATE_HANDLE)
        result["removed"] = root_qdisc(container, "lo").get("kind")
        if result["added"] != dict(expected, delay_ms=0) or result["composed"] != dict(expected, delay_ms=10):
            raise CheckError("netem did not keep the rate and limit: " + json.dumps(result), "kernel_unsupported")
        if result["removed"] != result["before"]:
            raise CheckError("The loopback kept %s after the owned qdisc was removed" % result["removed"],
                             "runtime_failure")
        result["status"] = "passed"
    except (check.CheckError, ValueError) as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", error=result.get("error", "Could not remove " + container),
                          failure_kind=result.get("failure_kind", "checker_failure"))
        (output / "rate-kernel.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def transfers(driver, paths, size, timeout, phase, output, together=False):
    """Sends size bytes on each path from the target's namespace; returns
    the sender's report with each transfer under its path name."""
    command = [str(size), str(timeout), "together" if together else "one-by-one"]
    for name, spec in paths.items():
        command += [spec["host"], str(spec["port"]), phase + " " + name]
    limit = timeout * (len(paths) + 1) + 60
    code, text = docker("exec", driver, "python3", "-c", SENDER, *command, check_exit=False, timeout=limit)
    with (output / "transfers.log").open("a") as log:
        log.write(phase + ": " + text)
    if code:
        raise CheckError("The sender failed (" + phase + "): " + text.strip(), "runtime_failure")
    report = json.loads(text.strip().splitlines()[-1])
    report["transfers"] = dict(zip(paths, report["transfers"]))
    return report


def seen_address(text):
    """The family and address that a dual-stack sink saw a sender come from."""
    address = ipaddress.ip_address(text)
    if address.version == 6 and address.ipv4_mapped:
        return 4, str(address.ipv4_mapped)
    return address.version, str(address)


def transfer_problems(phase, name, transfer, spec, size):
    """Whether a transfer carried exactly its bytes, over its path's family,
    from the target's address of that family."""
    problems = []
    if transfer.get("error"):
        return ["%s %s: %s" % (phase, name, transfer["error"])]
    if transfer.get("sent") != size or transfer.get("received") != size:
        problems.append("%s %s: sent %s and received %s of %d bytes" % (phase, name, transfer.get("sent"),
                                                                        transfer.get("received"), size))
    if transfer.get("sha256") != transfer.get("received_sha256"):
        problems.append("%s %s: the received SHA-256 differs" % (phase, name))
    try:
        seen = seen_address(transfer.get("seen_from", ""))
    except ValueError:
        seen = None
    if transfer.get("family") != spec["family"] or seen != (spec["family"], spec["source"]):
        problems.append("%s %s: sent over IPv%s, seen from %s; expected IPv%d from %s" % (
            phase, name, transfer.get("family"), transfer.get("seen_from"), spec["family"], spec["source"]))
    return problems


def start_transfers(helper, target, names, label, network, common, peers, leaves):
    """The private dual-stack network of a transfer scenario: the target, a
    shaping helper with NET_ADMIN and a sender in the target's namespace, and
    a sink for each peer. Returns each endpoint's addresses and the target's
    interface, and gives each leaf its peer's address."""
    docker("network", "create", "--internal", "--ipv6", "--label", label, network)
    docker("run", "--detach", "--label", label, "--pull=never", "--platform", target["platform"], "--name", names["target"],
           "--network", network, "--entrypoint=sleep", target["image_id"], "infinity")
    shared = "container:" + names["target"]
    docker("run", *common, "--name", names["shaper"], "--network", shared, "--cap-drop=ALL",
           "--cap-add=NET_ADMIN", "--entrypoint=sleep", helper["image_id"], "infinity")
    docker("run", *common, "--name", names["driver"], "--network", shared, "--cap-drop=ALL",
           "--entrypoint=sleep", helper["image_id"], "infinity")
    for peer in peers:
        docker("run", *common, "--name", names[peer], "--network", network, "--cap-drop=ALL",
               "--entrypoint=python3", helper["image_id"], "-c", SINK, str(SELECTED_PORT))
    endpoints = {}
    for role in ("target",) + tuple(peers):
        inspect = json.loads(docker("container", "inspect", names[role])[1])[0]
        endpoint = inspect["NetworkSettings"]["Networks"][network]
        endpoints[role] = {4: endpoint["IPAddress"], 6: endpoint["GlobalIPv6Address"], "mac": endpoint["MacAddress"]}
        if not endpoints[role][4] or not endpoints[role][6]:
            raise CheckError("The network gave %s no IPv4 or no IPv6 address" % role, "runtime_failure")
    namespaces = {docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip() for role in ("shaper", "driver")}
    if len(namespaces) != 1:
        raise CheckError("The helpers did not join one namespace: " + ", ".join(sorted(namespaces)))
    addresses = json.loads(docker("exec", names["shaper"], "ip", "-j", "address", "show")[1])
    interface = target_interface(addresses, endpoints["target"][4], endpoints["target"]["mac"])
    for leaf in leaves:
        leaf["peer"] = endpoints[leaf["role"]][leaf["family"]]
    return endpoints, interface


def transfer_path(endpoints, role, family):
    """A transfer from the target to a peer over one family, with the
    target's address that the peer must see."""
    return {"host": endpoints[role][family], "port": SELECTED_PORT, "family": family,
            "source": str(ipaddress.ip_address(endpoints["target"][family]))}


def wait_for_sinks(driver, paths):
    for name, spec in paths.items():
        code, text = docker("exec", driver, "python3", "-c", READY, spec["host"], str(spec["port"]), check_exit=False)
        if code:
            raise CheckError("No answer on the %s path: %s" % (name, text.strip()), "runtime_failure")


def rate_scenario(helper, target, run, rate_bit, output):
    """Limit the selected peers of the target's egress to a rate: baseline,
    rate, rate with a delay, a short queue, then restore. Every transfer must
    carry exactly its bytes over the selected family, the selected paths must
    stay under the rate and share it, an unselected peer must stay fast, and
    the restore must leave the original root qdisc, no filter and no helper."""
    leaves = layout(RATE_LEAVES)
    label = LABEL + "=" + run
    network = "ceph-extension-check-" + run
    roles = ("target", "shaper", "driver", "observer", "peer-b", RATE_CONTROL)
    names = {role: network + "-" + role for role in roles}
    rate_Bps = rate_bit // 8
    size = rate_Bps * RATE_TRANSFER_SECONDS
    timeout = RATE_TRANSFER_SECONDS * 15 + 30
    result = {"reference": target["reference"], "image_id": target["image_id"], "rate_bit": rate_bit,
              "queue_limit": DEFAULT_QUEUE_LIMIT, "size": size, "status": "running"}
    output.mkdir()
    common = ["--detach", "--label", label, "--pull=never", "--user=0:0", "--platform", helper["platform"]]
    try:
        endpoints, interface = start_transfers(helper, target, names, label, network, common, ("peer-b", RATE_CONTROL),
                                               leaves)
        device = interface["name"]
        shared = "container:" + names["target"]
        selected = {path_name(leaf["role"], leaf["family"], leaf["port"]): transfer_path(endpoints, leaf["role"],
                                                                                          leaf["family"])
                    for leaf in leaves}
        controls = {path_name(RATE_CONTROL, family, SELECTED_PORT): transfer_path(endpoints, RATE_CONTROL, family)
                    for family in (4, 6)}
        result.update(interface=interface, selected=selected, controls=controls)
        wait_for_sinks(names["driver"], dict(selected, **controls))

        def send(paths, phase, together=False):
            return transfers(names["driver"], paths, size, timeout, phase, output, together)

        def qdiscs(helper_name):
            return selector_qdiscs(tc(names[helper_name], "-j", "-s", "qdisc", "show", "dev", device))

        def change(netem):
            tc(names["shaper"], "qdisc", "change", "dev", device, "parent", BAND, "handle", CHILD, "netem", *netem)

        result["root_before"] = root_qdisc(names["shaper"], device)
        result["baseline"] = send(dict(selected, **controls), "baseline")
        install_hierarchy(names["shaper"], device, leaves, 0, rate_options(rate_bit, DEFAULT_QUEUE_LIMIT))
        raw = tc(names["shaper"], "-j", "filter", "show", "dev", device)
        (output / "filter.json").write_text(raw)
        result["selectors"] = selector_leaves(raw, leaves)
        result["applied"] = qdiscs("shaper")
        # The unselected peer runs first, so the child must count none of it.
        result["controls_rated"] = send(controls, "rated")
        result["after_controls"] = qdiscs("shaper")
        result["rated"] = send(selected, "rated")
        result["after_rated"] = qdiscs("shaper")
        # Both selected paths at once share the one rate.
        result["shared"] = send(selected, "shared", together=True)
        result["after_shared"] = qdiscs("shaper")
        # The rate composes with a delay in the same netem qdisc.
        change(rate_options(rate_bit, DEFAULT_QUEUE_LIMIT, RATE_DELAY_MS))
        result["composed_applied"] = qdiscs("shaper")
        first = dict([next(iter(selected.items()))])
        result["composed"] = send(first, "composed")
        # A short queue overflows: netem drops and counts what finds it full,
        # and TCP still delivers every byte.
        change(rate_options(rate_bit, QUEUE_PROBE_LIMIT))
        result["queue_applied"] = qdiscs("shaper")
        result["queue"] = send(first, "queue")
        result["after_queue"] = qdiscs("shaper")
        result["removed_preferences"] = remove_hierarchy(names["shaper"], device, leaves)
        result["root_after"] = root_qdisc(names["shaper"], device)
        result["filters_after"] = json.loads(tc(names["shaper"], "-j", "filter", "show", "dev", device))
        # No helper stays behind, and a new one without NET_ADMIN finds the
        # original root qdisc and no filter.
        docker("rm", "--force", names["shaper"])
        result["shaper_left"] = docker("ps", "--all", "--quiet", "--filter", "name=^" + names["shaper"] + "$")[1].split()
        docker("run", *common, "--name", names["observer"], "--network", shared, "--cap-drop=ALL",
               "--entrypoint=sleep", helper["image_id"], "infinity")
        result["observed_root"] = root_qdisc(names["observer"], device)
        result["observed_filters"] = json.loads(tc(names["observer"], "-j", "filter", "show", "dev", device))
        result["restored"] = send(selected, "restored")
        problems = rate_problems(result, rate_bit)
        if problems:
            raise CheckError("; ".join(problems), "runtime_failure")
        result["status"] = "passed"
    except (check.CheckError, KeyError, ValueError) as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def rate_problems(result, rate_bit):
    """What a rate scenario's observations do not show. The configured state
    comes from tc; the throughput is what the transfers achieved."""
    problems = []
    rate_Bps, size = rate_bit / 8, result["size"]
    specs = dict(result["selected"], **result["controls"])

    def goodput(phase, name, transfer, low, high=None):
        value = transfer.get("goodput_Bps")
        if value is None or value < low * rate_Bps or (high is not None and value > high * rate_Bps):
            problems.append("%s %s: %s B/s, expected %s%s times the rate of %d B/s" % (
                phase, name, value, low, " to %s" % high if high is not None else " or more", rate_Bps))

    for phase in ("baseline", "controls_rated", "rated", "shared", "composed", "queue", "restored"):
        for name, transfer in result[phase]["transfers"].items():
            problems += transfer_problems(phase, name, transfer, specs[name], size)
    for phase in ("baseline", "controls_rated", "restored"):
        for name, transfer in result[phase]["transfers"].items():
            goodput(phase, name, transfer, UNSHAPED_FLOOR)
    for name, transfer in result["rated"]["transfers"].items():
        goodput("rated", name, transfer, RATE_FLOOR, RATE_CEILING)
    shared = result["shared"]["aggregate_Bps"]
    if shared is None or not RATE_FLOOR * rate_Bps <= shared <= RATE_CEILING * rate_Bps:
        problems.append("shared: %s B/s together, expected %s to %s times the rate" % (shared, RATE_FLOOR, RATE_CEILING))
    for name, transfer in result["composed"]["transfers"].items():
        goodput("composed", name, transfer, COMPOSED_FLOOR, RATE_CEILING)
        if (transfer.get("connect_ms") or 0) < RATE_DELAY_MS:
            problems.append("composed %s: connected in %s ms under a %d ms delay" % (name, transfer.get("connect_ms"),
                                                                                    RATE_DELAY_MS))
    for name, transfer in result["queue"]["transfers"].items():
        goodput("queue", name, transfer, 0, RATE_CEILING)
    for phase, delay, limit in (("applied", 0, DEFAULT_QUEUE_LIMIT), ("composed_applied", RATE_DELAY_MS, DEFAULT_QUEUE_LIMIT),
                                ("queue_applied", 0, QUEUE_PROBE_LIMIT)):
        state = result[phase]
        if (state["rate_bit"], state["limit"], state["delay_ms"]) != (rate_bit, limit, delay):
            problems.append("%s: tc reports rate %s bit/s, limit %s, delay %s ms; requested %d, %d, %d" % (
                phase, state["rate_bit"], state["limit"], state["delay_ms"], rate_bit, limit, delay))
    if result["after_controls"]["counters"]["packets"] != 0:
        problems.append("the child counted %r packets of the unselected peer" % result["after_controls"]["counters"]["packets"])
    if not result["after_rated"]["counters"]["packets"]:
        problems.append("the child counted no selected packets")
    if not result["after_queue"]["counters"]["drops"] > result["queue_applied"]["counters"]["drops"]:
        problems.append("the child dropped nothing with a queue of %d packets: %s"
                        % (QUEUE_PROBE_LIMIT, json.dumps(result["after_queue"]["counters"])))
    before = result["root_before"]
    for phase in ("root_after", "observed_root"):
        after = result[phase]
        if (after.get("kind"), after.get("handle")) != (before.get("kind"), before.get("handle")):
            problems.append("%s: root qdisc %s %s, %s %s before" % (phase, after.get("kind"), after.get("handle"),
                                                                    before.get("kind"), before.get("handle")))
    if result["filters_after"] or result["observed_filters"]:
        problems.append("filters remain: " + json.dumps(result["filters_after"] or result["observed_filters"]))
    if result["shaper_left"]:
        problems.append("the shaping helper remains: " + ", ".join(result["shaper_left"]))
    return problems


def fault_command(netem):
    return ("qdisc", "add", "dev", "lo", "root", "handle", FAULT_HANDLE, "netem") + tuple(netem)


def faults_parser(image, output):
    """Whether the image's tc parses every fault with a correlation and the
    zero-delay duplicate encoding: with no capability, the kernel refuses
    each request, and a tc that cannot parse one fails before it asks. This
    depends on the image alone. A reorder without a delay is recorded: tc
    refuses it itself."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"container": container, "probes": {}}
    try:
        docker("run", "--detach", "--name", container, "--label", LABEL + "=faults-parser", "--pull=never",
               "--user=0:0", "--network=none", "--cap-drop=ALL", "--platform", image["platform"],
               "--entrypoint=sleep", image["image_id"], "infinity")
        for name, spec in FAULT_PROBES.items():
            command = fault_command(spec["netem"])
            code, text = docker("exec", container, "tc", *command, check_exit=False)
            result["probes"][name] = {"command": ["tc", *command], "exit_code": code, "output": text.strip()}
            if code == 0:
                raise CheckError("tc changed the loopback without NET_ADMIN", "checker_failure")
            if "Operation not permitted" not in text:
                kind = classify(text)
                raise CheckError("tc did not parse the %s probe: %s" % (name, text.strip()),
                                 "image_unsupported" if kind == "image_unsupported" else "runtime_failure")
        command = fault_command(REORDER_WITHOUT_DELAY)
        code, text = docker("exec", container, "tc", *command, check_exit=False)
        result["reorder_without_delay"] = {
            "command": ["tc", *command], "exit_code": code, "output": text.strip(),
            "outcome": "refused_by_tc" if "reordering not possible" in text else
                       "reached_kernel" if "Operation not permitted" in text else "other"}
        result["status"] = "passed"
    except check.CheckError as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", error=result.get("error", "Could not remove " + container),
                          failure_kind=result.get("failure_kind", "checker_failure"))
        (output / "faults-parser.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def read_json(text, what):
    """tc's or a counter reader's JSON; anything else is a runtime failure,
    not a pass."""
    try:
        return json.loads(text)
    except ValueError as error:
        raise CheckError("%s is not JSON: %s" % (what, text.strip()[:200]), "runtime_failure") from error


def fault_root_state(qdisc):
    """The delay, jitter, rate, faults and gap of the owned netem root."""
    if qdisc.get("kind") != "netem" or qdisc.get("handle") != FAULT_HANDLE:
        raise CheckError("The root qdisc is not the owned netem qdisc: " + json.dumps(qdisc), "runtime_failure")
    options = qdisc.get("options") or {}
    delay = options.get("delay") or {}
    faults, gap = netem_faults(options)
    return {"delay_ms": round(delay.get("delay", 0) * 1000, 3), "jitter_ms": round(delay.get("jitter", 0) * 1000, 3),
            "rate_bit": netem_rate(options), "faults": faults, "gap": gap}


def fault_mismatches(spec, state):
    """How an installed netem state differs from a requested one: each
    fault's percent and correlation, the gap, the delay, jitter and rate."""
    problems = []
    for name in FAULTS:
        wanted, got = spec["faults"][name], state["faults"][name]
        if wanted is None:
            if got is not None:
                problems.append("%s %s is installed but was not requested" % (name, json.dumps(got)))
        elif got is None:
            problems.append("%s is missing" % name)
        elif got["correlation"] is None:
            problems.append("%s has no correlation" % name)
        elif abs(got["percent"] - wanted[0]) > 1e-4 or abs(got["correlation"] - wanted[1]) > 1e-4:
            problems.append("%s is %s%% with correlation %s%%, requested %s%% and %s%%" % (
                name, got["percent"], got["correlation"], wanted[0], wanted[1]))
    if state["gap"] != spec["gap"]:
        problems.append("gap %s, expected %s" % (state["gap"], spec["gap"]))
    for key in ("delay_ms", "jitter_ms", "rate_bit"):
        if state[key] != spec[key]:
            problems.append("%s %s, requested %s" % (key, state[key], spec[key]))
    return problems


def faults_kernel(image, output):
    """Install each fault probe on the loopback of a disposable namespace,
    read every probability, correlation and the gap back from tc's JSON, and
    remove the owned handle. tc parsed them already, so a kernel that does
    not keep one is kernel_unsupported. The plain duplicate encoding is
    recorded, not relied on."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    result = {"container": container, "probes": {}}
    try:
        docker("run", "--detach", "--name", container, "--label", LABEL + "=faults-kernel", "--pull=never",
               "--user=0:0", "--network=none", "--cap-drop=ALL", "--cap-add=NET_ADMIN", "--platform", image["platform"],
               "--entrypoint=sleep", image["image_id"], "infinity")
        result["kernel"] = docker("exec", container, "python3", "-c", KERNEL)[1].strip()
        result["before"] = root_qdisc(container, "lo").get("kind")

        def install(netem):
            tc(container, *fault_command(netem))
            try:
                return fault_root_state(root_qdisc(container, "lo"))
            finally:
                tc(container, "qdisc", "del", "dev", "lo", "root", "handle", FAULT_HANDLE)

        problems, unremoved = [], []
        for name, spec in FAULT_PROBES.items():
            probe = result["probes"][name] = {"command": ["tc", *fault_command(spec["netem"])],
                                              "requested": {key: spec[key] for key in ("faults", "gap", "delay_ms")}}
            probe["installed"] = install(spec["netem"])
            probe["removed"] = root_qdisc(container, "lo").get("kind")
            problems += [name + ": " + problem for problem in fault_mismatches(spec, probe["installed"])]
            if probe["removed"] != result["before"]:
                unremoved.append(name)
        plain = result["plain_duplicate"] = {"command": ["tc", *fault_command(PLAIN_DUPLICATE)]}
        try:
            plain["installed"] = install(PLAIN_DUPLICATE)
            plain["correlation_kept"] = (plain["installed"]["faults"]["duplicate"] or {}).get("correlation") == 10
        except CheckError as error:
            plain["error"] = str(error)
        result["removed"] = root_qdisc(container, "lo").get("kind")
        if unremoved or result["removed"] != result["before"]:
            raise CheckError("The loopback kept another root qdisc after the owned one was removed: " +
                             ", ".join(unremoved or ["plain duplicate"]), "runtime_failure")
        if problems:
            raise CheckError("netem did not keep the packet faults: " + "; ".join(problems), "kernel_unsupported")
        result["status"] = "passed"
    except check.CheckError as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    except ValueError as error:
        result.update(status="failed", error="tc printed JSON that cannot be read: " + str(error),
                      failure_kind="runtime_failure")
    finally:
        result["cleanup"] = remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", error=result.get("error", "Could not remove " + container),
                          failure_kind=result.get("failure_kind", "checker_failure"))
        (output / "faults-kernel.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def receiver_counters(container):
    """The raw TCP and IP counters of a receiver's namespace that the effects
    are read from. A missing or unreadable counter fails the scenario: an
    effect that cannot be observed is not a pass."""
    code, text = docker("exec", container, "python3", "-c", COUNTERS, check_exit=False)
    if code:
        raise CheckError("The receiver's counters could not be read: " + text.strip(), "runtime_failure")
    tables = read_json(text.strip().splitlines()[-1] if text.strip() else "", "The receiver's counters")
    counters = {}
    for table, names in RAW_COUNTERS.items():
        for name in names:
            value = (tables.get(table) or {}).get(name) if isinstance(tables, dict) else None
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise CheckError("The receiver reports no %s.%s counter: %s" % (table, name, json.dumps(value)),
                                 "runtime_failure")
            counters[table + "." + name] = value
    return counters


def counter_delta(before, after):
    """The effect counters that one transfer raised; a counter that went
    back is a broken observation."""
    raw = {key: after[key] - before[key] for key in before}
    if any(value < 0 for value in raw.values()):
        raise CheckError("A receiver counter went back: " + json.dumps(raw), "runtime_failure")
    effects = {name: sum(raw[key] for key in keys) for name, keys in EFFECT_COUNTERS.items()}
    return dict(effects, raw=raw)


def offloads(container, interface):
    code, text = docker("exec", container, "python3", "-c", OFFLOADS, interface, check_exit=False)
    if code:
        return {"error": text.strip()[-300:]}
    try:
        return json.loads(text.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": text.strip()[-300:]}


def fault_scenario(helper, target, run, output):
    """Each packet fault on the selected peers of the target's egress, one
    hierarchy per effect: baseline, then for each effect the unselected peer
    first and the selected peer over IPv4 and IPv6, each transfer observed in
    the receiver's kernel counters, then the hierarchy removed. Every
    transfer must carry exactly its bytes; the restore must leave the
    original root qdisc, no filter and no helper, and the counters at their
    noise."""
    leaves = layout(FAULT_LEAVES)
    label = LABEL + "=" + run
    network = "ceph-extension-check-" + run
    roles = ("target", "shaper", "driver", "observer", "peer-b", FAULT_CONTROL)
    names = {role: network + "-" + role for role in roles}
    size = FAULT_TRANSFER_BYTES
    result = {"reference": target["reference"], "image_id": target["image_id"], "helper_image_id": helper["image_id"],
              "size": size, "status": "running", "effects": {}}
    output.mkdir()
    common = ["--detach", "--label", label, "--pull=never", "--user=0:0", "--platform", helper["platform"]]
    try:
        endpoints, interface = start_transfers(helper, target, names, label, network, common, ("peer-b", FAULT_CONTROL),
                                               leaves)
        device = interface["name"]
        shared = "container:" + names["target"]
        selected = {path_name(leaf["role"], leaf["family"], leaf["port"]): transfer_path(endpoints, leaf["role"],
                                                                                          leaf["family"])
                    for leaf in leaves}
        controls = {path_name(FAULT_CONTROL, family, SELECTED_PORT): transfer_path(endpoints, FAULT_CONTROL, family)
                    for family in (4, 6)}
        receivers = {name: names[name.split()[0]] for name in list(selected) + list(controls)}
        result.update(interface=interface, selected=selected, controls=controls)
        wait_for_sinks(names["driver"], dict(selected, **controls))
        peer_addresses = json.loads(docker("exec", names["peer-b"], "ip", "-j", "address", "show")[1])
        peer_interface = target_interface(peer_addresses, endpoints["peer-b"][4], endpoints["peer-b"]["mac"])
        result["offloads"] = {"sender": offloads(names["driver"], device),
                              "receiver": offloads(names["peer-b"], peer_interface["name"])}

        def observe(paths, phase):
            """Each path's transfer alone, between two reads of its
            receiver's counters."""
            observed = {}
            for name, spec in paths.items():
                before = receiver_counters(receivers[name])
                transfer = transfers(names["driver"], {name: spec}, size, FAULT_TRANSFER_TIMEOUT, phase, output)
                after = receiver_counters(receivers[name])
                observed[name] = {"transfer": transfer["transfers"][name], "counters": counter_delta(before, after)}
            return observed

        def qdiscs():
            return selector_qdiscs(tc(names["shaper"], "-j", "-s", "qdisc", "show", "dev", device))

        result["root_before"] = root_qdisc(names["shaper"], device)
        result["baseline"] = observe(dict(selected, **controls), "baseline")
        for effect, spec in FAULT_EFFECTS.items():
            phase = result["effects"][effect] = {
                "requested": {key: spec[key] for key in ("netem", "faults", "gap", "delay_ms", "rate_bit", "counters")}}
            install_hierarchy(names["shaper"], device, leaves, 0, spec["netem"])
            raw = tc(names["shaper"], "-j", "filter", "show", "dev", device)
            (output / ("filter-" + effect + ".json")).write_text(raw)
            phase["selectors"] = selector_leaves(raw, leaves)
            phase["applied"] = qdiscs()
            # The unselected peer runs first, so the child must count none of it.
            phase["controls"] = observe(controls, effect + " control")
            phase["after_controls"] = qdiscs()
            phase["selected"] = observe(selected, effect)
            phase["after_selected"] = qdiscs()
            phase["removed_preferences"] = remove_hierarchy(names["shaper"], device, leaves)
            phase["root_after"] = root_qdisc(names["shaper"], device)
            phase["filters_after"] = json.loads(tc(names["shaper"], "-j", "filter", "show", "dev", device))
        # No helper stays behind, and a new one without NET_ADMIN finds the
        # original root qdisc and no filter.
        docker("rm", "--force", names["shaper"])
        result["shaper_left"] = docker("ps", "--all", "--quiet", "--filter", "name=^" + names["shaper"] + "$")[1].split()
        docker("run", *common, "--name", names["observer"], "--network", shared, "--cap-drop=ALL",
               "--entrypoint=sleep", helper["image_id"], "infinity")
        result["observed_root"] = root_qdisc(names["observer"], device)
        result["observed_filters"] = json.loads(tc(names["observer"], "-j", "filter", "show", "dev", device))
        result["restored"] = observe(selected, "restored")
        problems = fault_problems(result)
        if problems:
            raise CheckError("; ".join(problems), "runtime_failure")
        result["status"] = "passed"
    except (check.CheckError, KeyError, ValueError) as error:
        result.update(status="failed", error=str(error), failure_kind=getattr(error, "kind", "checker_failure"))
    except KeyboardInterrupt:
        result.update(status="failed", error="cancelled", failure_kind="checker_failure", cancelled=True)
        raise
    finally:
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def fault_problems(result):
    """What a packet-fault scenario's observations do not show. The
    installed state comes from tc, the effects from the receiver's kernel
    counters, and the application outcome from the transfers' bytes and
    digests; each is checked on its own. The noise of a counter is the most
    that any transfer without a fault raised it."""
    problems = []
    size = result["size"]
    specs = dict(result["selected"], **result["controls"])
    baseline = list(result["baseline"].values())
    noise = {name: max(observation["counters"][name] for observation in baseline) for name in EFFECT_COUNTERS}
    result["noise"] = noise

    def transfers_of(phase, observations):
        for name, observation in observations.items():
            problems.extend(transfer_problems(phase, name, observation["transfer"], specs[name], size))

    transfers_of("baseline", result["baseline"])
    transfers_of("restored", result["restored"])
    for effect, phase in result["effects"].items():
        spec = FAULT_EFFECTS[effect]
        transfers_of(effect + " control", phase["controls"])
        transfers_of(effect, phase["selected"])
        problems.extend("%s applied: %s" % (effect, problem) for problem in fault_mismatches(spec, phase["applied"]))
        if phase["after_controls"]["counters"]["packets"] != 0:
            problems.append("%s: the child counted %r packets of the unselected peer"
                            % (effect, phase["after_controls"]["counters"]["packets"]))
        if not phase["after_selected"]["counters"]["packets"]:
            problems.append("%s: the child counted no selected packets" % effect)
        for counter in spec["counters"]:
            floor = max(EFFECT_FLOOR, noise[counter] + EFFECT_MARGIN)
            for name, observation in phase["selected"].items():
                value = observation["counters"][counter]
                if value < floor:
                    problems.append("%s %s: %s rose by %d, expected at least %d" % (effect, name, counter, value, floor))
            for name, observation in phase["controls"].items():
                value = observation["counters"][counter]
                if value > noise[counter] + CONTROL_ALLOWANCE:
                    problems.append("%s control %s: %s rose by %d, noise %d" % (effect, name, counter, value,
                                                                              noise[counter]))
        root = phase["root_after"]
        if (root.get("kind"), root.get("handle")) != (result["root_before"].get("kind"), result["root_before"].get("handle")):
            problems.append("%s: root qdisc %s %s after removal" % (effect, root.get("kind"), root.get("handle")))
        if phase["filters_after"]:
            problems.append("%s: filters remain: %s" % (effect, json.dumps(phase["filters_after"])))
    for name, observation in result["restored"].items():
        for counter in EFFECT_COUNTERS:
            if observation["counters"][counter] > noise[counter] + CONTROL_ALLOWANCE:
                problems.append("restored %s: %s rose by %d, noise %d" % (name, counter, observation["counters"][counter],
                                                                          noise[counter]))
    before, after = result["root_before"], result["observed_root"]
    if (after.get("kind"), after.get("handle")) != (before.get("kind"), before.get("handle")):
        problems.append("observed_root: root qdisc %s %s, %s %s before" % (after.get("kind"), after.get("handle"),
                                                                           before.get("kind"), before.get("handle")))
    if result["observed_filters"]:
        problems.append("filters remain: " + json.dumps(result["observed_filters"]))
    if result["shaper_left"]:
        problems.append("the shaping helper remains: " + ", ".join(result["shaper_left"]))
    return problems


# Functional check of the packet-capture helper (docs/EXTENSIONS.md). A
# capturing helper joins a target container's namespace on a private bridge
# as the image's own user with NET_RAW alone; a peer on the bridge exchanges
# TCP with a server in that namespace on the selected and on an excluded port.
CAPTURE_PORT, CAPTURE_EXCLUDED_PORT = 7000, 7001
CAPTURE_SNAPLEN = 128
CAPTURE_PACKETS = 1000
CAPTURE_BOUND = 3
CAPTURE_RESPONSE = 1000
CAPTURE_READY_TIMEOUT = 15
CAPTURE_STOP_TIMEOUT = 15
CAPTURE_MISSING_INTERFACE = "ctc-missing0"
CAPTURE_INVALID_FILTER = "tcp portx %d" % CAPTURE_PORT
PCAP_HEADER = 24
PCAP_RECORD = 16


def capture_request(port):
    return b"capture-request-%d\n" % port


def capture_token(port):
    return b"capture-response-%d-" % port


# Answers each request line on every port given with argv[1] bytes of the
# port's own token; runs in the target's namespace without any capability.
# It listens over IPv4 and, where the namespace has IPv6, over IPv6 alone on
# a second socket, so that the IPv4 side is the same on every network.
CAPTURE_SERVER = """import socket, sys, threading
size = int(sys.argv[1])
def serve(port, family):
    s = socket.socket(family)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET:
        s.bind(("0.0.0.0", port))
    else:
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            s.bind(("::", port))
        except OSError:
            return
    s.listen(16)
    token = b"capture-response-%d-" % port
    body = (token * (size // len(token) + 1))[:size]
    while True:
        c, _ = s.accept()
        try:
            data = b""
            while not data.endswith(b"\\n"):
                chunk = c.recv(256)
                if not chunk:
                    break
                data += chunk
            if data:
                c.sendall(body)
        except OSError:
            pass
        finally:
            c.close()
for port in sys.argv[2:]:
    for family in (socket.AF_INET, socket.AF_INET6):
        threading.Thread(target=serve, args=(int(port), family)).start()
"""

# One request and its whole answer per port given, from the peer; from the
# source port argv[3] when it is not 0, so that a connection can be told
# apart in the capture.
CAPTURE_EXCHANGE = """import json, socket, sys
host, size, source = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
results = []
for port in map(int, sys.argv[4:]):
    token = b"capture-response-%d-" % port
    with socket.create_connection((host, port), timeout=10, source_address=("", source) if source else None) as c:
        local = c.getsockname()[1]
        c.sendall(b"capture-request-%d\\n" % port)
        data = b""
        while True:
            chunk = c.recv(4096)
            if not chunk:
                break
            data += chunk
    if data != (token * (size // len(token) + 1))[:size]:
        raise SystemExit("port %d answered %d unexpected bytes" % (port, len(data)))
    results.append({"address": host, "port": port, "source_port": local, "received": len(data)})
print(json.dumps(results))
"""

# The interface of the namespace with the given MAC address, from sysfs.
CAPTURE_INTERFACE = """import json, os, sys
found = []
for name in sorted(os.listdir("/sys/class/net")):
    try:
        with open("/sys/class/net/%s/address" % name) as f:
            address = f.read().strip()
        with open("/sys/class/net/%s/ifindex" % name) as f:
            index = int(f.read())
    except OSError:
        continue
    if address == sys.argv[1].lower():
        found.append({"name": name, "index": index})
print(json.dumps(found))
"""

# The capture runs under sh, which records tcpdump's PID and, once it ends,
# its exit status; $0 is the base path of the capture's files.
CAPTURE_WRAPPER = 'tcpdump "$@" 2>"$0.stderr" & echo $! >"$0.pid"; wait $!; echo $? >"$0.status"'

# The capture's standard error, PID, exit status and output size.
CAPTURE_STATE = """import json, os, sys
base = sys.argv[1]
def read(suffix):
    try:
        with open(base + suffix) as f:
            return f.read()
    except OSError:
        return None
def number(text):
    return int(text) if text and text.endswith("\\n") and text.strip().isdigit() else None
size = os.path.getsize(base + ".pcap") if os.path.exists(base + ".pcap") else None
print(json.dumps({"stderr": read(".stderr") or "", "pid": number(read(".pid")),
                  "status": number(read(".status")), "size": size}))
"""

CAPTURE_SIGNAL = "import os, signal, sys; os.kill(int(sys.argv[1]), getattr(signal, sys.argv[2]))"
# The wrapper's status of a tcpdump ended by SIGKILL: 128 + 9.
CAPTURE_KILLED = 137
CAPTURE_UID = "import json, os; print(json.dumps([os.getuid(), os.geteuid()]))"

READY_LINE = re.compile(r"tcpdump: listening on (\S+), link-type (\S+) .*, snapshot length (\d+) bytes")
STATISTICS = {"captured": "captured", "received_by_filter": "received by filter",
              "dropped_by_kernel": "dropped by kernel", "dropped_by_interface": "dropped by interface"}
# tcpdump prints these three after a capture; the last is unknown when missing.
REQUIRED_STATISTICS = ("captured", "received_by_filter", "dropped_by_kernel")


def capture_ready(stderr, interface, snaplen):
    """Whether tcpdump announced the requested interface, Ethernet and snaplen."""
    for line in stderr.splitlines():
        match = READY_LINE.fullmatch(line.strip())
        if match and match.groups() == (interface, "EN10MB", str(snaplen)):
            return True
    return False


def capture_statistics(stderr):
    """tcpdump's closing statistics; one that it did not print is None (unknown), never zero."""
    statistics = dict.fromkeys(STATISTICS)
    for line in stderr.splitlines():
        for key, label in STATISTICS.items():
            match = re.fullmatch(r"(\d+) packets? " + label, line.strip())
            if match:
                statistics[key] = int(match.group(1))
    return statistics


def classify_capture(code, stderr):
    """The kind of a tcpdump that failed to capture."""
    text = stderr.lower()
    if "can't parse filter expression" in text:
        return "invalid_filter"
    if "no such device" in text or "doesn't exist" in text:
        return "unavailable_interface"
    if "operation not permitted" in text or "permission" in text:
        return "permission_denied"
    if "error while loading shared libraries" in text or "executable file not found" in text or code in (126, 127):
        return "loading_failure"
    return "capture_failure"


def parse_pcap(data, snaplen):
    """The records of a classic pcap file as (included bytes, original length),
    with the problems of its header and records."""
    problems, records = [], []
    if len(data) < PCAP_HEADER:
        return records, ["%d bytes, shorter than a pcap header" % len(data)]
    magic, major, minor, _, _, header_snaplen, link = struct.unpack_from("<IHHiIII", data)
    if magic != 0xa1b2c3d4:
        problems.append("magic %#x is not classic microsecond pcap" % magic)
    if (major, minor) != (2, 4):
        problems.append("version %d.%d" % (major, minor))
    if header_snaplen != snaplen:
        problems.append("snaplen %d, requested %d" % (header_snaplen, snaplen))
    if link != 1:
        problems.append("link type %d, not Ethernet" % link)
    if problems:
        return records, problems
    offset = PCAP_HEADER
    while offset < len(data):
        if offset + PCAP_RECORD > len(data):
            problems.append("a record header is cut at byte %d" % offset)
            break
        _, microseconds, included, original = struct.unpack_from("<IIII", data, offset)
        # A complete record header is checked even when its data is cut, so
        # that a cut tail never hides an invalid header.
        if microseconds >= 1000000 or included > snaplen or included > original:
            problems.append("record %d has %d of %d bytes at %d us" % (len(records), included, original,
                                                                       microseconds))
        frame = data[offset + PCAP_RECORD:offset + PCAP_RECORD + included]
        offset += PCAP_RECORD + included
        if len(frame) != included:
            problems.append("a record is cut at byte %d" % (offset - included))
            break
        records.append((frame, original))
    return records, problems


def tcp_segment(frame):
    """(source, destination, source port, destination port, flags, payload) of
    an Ethernet/IPv4/TCP frame or of an Ethernet/IPv6/TCP frame whose TCP
    header follows the IPv6 base header directly, or None. Addresses are in
    their compressed text form."""
    if len(frame) >= 14 + 20 and frame[12:14] == b"\x08\x00" and frame[14] >> 4 == 4:
        header = (frame[14] & 0x0f) * 4
        if frame[14 + 9] != 6 or len(frame) < 14 + header + 20:
            return None
        tcp = 14 + header
        source, destination = (str(ipaddress.IPv4Address(frame[14 + 12:14 + 16])),
                               str(ipaddress.IPv4Address(frame[14 + 16:14 + 20])))
    elif len(frame) >= 14 + 40 and frame[12:14] == b"\x86\xdd" and frame[14] >> 4 == 6:
        # Next header 6: no extension header between IPv6 and TCP.
        if frame[14 + 6] != 6 or len(frame) < 14 + 40 + 20:
            return None
        tcp = 14 + 40
        source, destination = (str(ipaddress.IPv6Address(frame[14 + 8:14 + 24])),
                               str(ipaddress.IPv6Address(frame[14 + 24:14 + 40])))
    else:
        return None
    sport, dport = struct.unpack_from(">HH", frame, tcp)
    flags = frame[tcp + 13]
    payload = frame[tcp + (frame[tcp + 12] >> 4) * 4:]
    return source, destination, sport, dport, flags, payload


def options_segment(frame):
    """(segment, header) of an Ethernet/IPv6 frame that carries exactly one
    Destination Options header (next header 60) directly before its TCP
    header: the TCP segment as tcp_segment() returns it, and the whole options
    header. Any other frame is (tcp_segment(frame), None). A frame whose
    options header declares more than the frame holds, or is followed by
    anything but TCP, is (None, None)."""
    if not (len(frame) >= 14 + 40 and frame[12:14] == b"\x86\xdd" and frame[14] >> 4 == 6 and frame[14 + 6] == 60):
        return tcp_segment(frame), None
    start = 14 + 40
    if len(frame) < start + 2:
        return None, None
    length = (frame[start + 1] + 1) * 8
    if frame[start] != 6 or len(frame) < start + length + 20:
        return None, None
    tcp = start + length
    source, destination = (str(ipaddress.IPv6Address(frame[14 + 8:14 + 24])),
                           str(ipaddress.IPv6Address(frame[14 + 24:14 + 40])))
    sport, dport = struct.unpack_from(">HH", frame, tcp)
    flags = frame[tcp + 13]
    payload = frame[tcp + (frame[tcp + 12] >> 4) * 4:]
    return (source, destination, sport, dport, flags, payload), bytes(frame[start:tcp])


def capture_flow(records, peer, target, snaplen, options=False):
    """Summary and problems of a capture that must hold only the TCP flow
    between the peer and the target's selected port, in both directions.
    With options, a frame may also carry one Destination Options header before
    TCP: the summary then counts the frames with it in each direction, marks
    the SYN and the request that carried it, and lists each distinct header."""
    summary = {"records": len(records), "to_target": 0, "from_target": 0, "truncated": 0}
    if options:
        summary["options"] = {"to_target": 0, "from_target": 0, "headers": [], "seen": []}
    problems = []
    seen, carried = set(), set()
    # The same text form as tcp_segment(), whatever form the engine reported.
    peer, target = str(ipaddress.ip_address(peer)), str(ipaddress.ip_address(target))
    for index, (frame, original) in enumerate(records):
        segment, header = options_segment(frame) if options else (tcp_segment(frame), None)
        if segment is None:
            problems.append("record %d is not TCP over IPv4 or IPv6" % index)
            continue
        source, destination, sport, dport, flags, payload = segment
        if header is not None and header.hex() not in summary["options"]["headers"]:
            summary["options"]["headers"].append(header.hex())
        if (source, destination, dport) == (peer, target, CAPTURE_PORT):
            summary["to_target"] += 1
            if header is not None:
                summary["options"]["to_target"] += 1
            if flags & 0x12 == 0x02:
                seen.add("syn")
                if header is not None:
                    carried.add("syn")
            if payload.startswith(capture_request(CAPTURE_PORT)):
                seen.add("request")
                if header is not None:
                    carried.add("request")
        elif (source, destination, sport) == (target, peer, CAPTURE_PORT):
            summary["from_target"] += 1
            if header is not None:
                summary["options"]["from_target"] += 1
            if flags & 0x12 == 0x12:
                seen.add("syn_ack")
            if payload.startswith(capture_token(CAPTURE_PORT)):
                seen.add("response")
        else:
            problems.append("record %d is outside the filter: %s:%d > %s:%d" % (index, source, sport,
                                                                                 destination, dport))
        if len(frame) == snaplen < original:
            summary["truncated"] += 1
    summary["seen"] = sorted(seen)
    if options:
        summary["options"]["seen"] = sorted(carried)
    return summary, problems


def capture_problems(kind, state, data, peer, target, snaplen, packets):
    """Summary and problems of one finished capture: kind is "traffic" (the
    selected flow both ways and nothing else), "ipv6" (the same for an IPv6
    peer and target, without any IPv4 record), "empty" (a valid file without
    records) or "bound" (exactly `packets` records of the selected flow)."""
    problems = []
    if state["status"] != 0:
        problems.append("tcpdump exited with %s" % state["status"])
    statistics = capture_statistics(state["stderr"])
    missing = [key for key in REQUIRED_STATISTICS if statistics[key] is None]
    if missing:
        problems.append("no statistics for " + ", ".join(missing))
    records, pcap_problems = parse_pcap(data, snaplen)
    problems += pcap_problems
    limit = PCAP_HEADER + packets * (PCAP_RECORD + snaplen)
    if len(data) > limit:
        problems.append("%d bytes, over the bound of %d" % (len(data), limit))
    summary, flow_problems = capture_flow(records, peer, target, snaplen, options=kind == "ipv6_ext")
    problems += flow_problems
    summary.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), statistics=statistics,
                   byte_bound=limit)
    if statistics["captured"] is not None and statistics["captured"] != len(records):
        problems.append("%d packets captured, %d records" % (statistics["captured"], len(records)))
    if kind == "ipv6_ext":
        # The client sets the header on its socket, so its SYN and request
        # must carry exactly that header; the plain replies keep the flow
        # complete. Plain traffic alone never passes.
        carried = summary["options"]
        if not carried["to_target"]:
            problems.append("no selected packet carries the Destination Options header")
        missing = {"syn", "request"} - set(carried["seen"])
        if missing:
            problems.append("the header is missing from the client's " + ", ".join(sorted(missing)))
        if carried["headers"] != [EXT_HEADER.hex()] and carried["to_target"]:
            problems.append("options headers %s, requested %s" % (",".join(carried["headers"]), EXT_HEADER.hex()))
        if carried["from_target"]:
            problems.append("%d replies carry an options header that only the client sets" % carried["from_target"])
    if kind in ("ipv6", "ipv6_ext"):
        summary["ipv4_records"] = sum(1 for frame, _ in records if frame[12:14] == b"\x08\x00")
        if summary["ipv4_records"]:
            problems.append("%d IPv4 records in an IPv6 capture" % summary["ipv4_records"])
    if kind in ("traffic", "ipv6", "ipv6_ext"):
        absent = {"syn", "syn_ack", "request", "response"} - set(summary["seen"])
        if absent:
            problems.append("the selected flow lacks " + ", ".join(sorted(absent)))
        if not summary["truncated"]:
            problems.append("no record was cut at the snaplen")
    elif kind == "empty":
        if records or len(data) != PCAP_HEADER:
            problems.append("an empty capture holds %d records in %d bytes" % (len(records), len(data)))
    elif kind == "bound":
        if len(records) != packets:
            problems.append("%d records, bound %d" % (len(records), packets))
    return summary, problems


def cut_tail(problems):
    """Split a cut final record off the problems of parse_pcap(): an abrupt
    end may leave one, which is partial output, not a malformed file."""
    cut = [problem for problem in problems if problem.startswith(("a record header is cut", "a record is cut"))]
    return [problem for problem in problems if problem not in cut], bool(cut)


def restart_records(records, peer, targets, before, after):
    """Problems of records between the peer and any of the target's addresses
    on the selected port that are not of the peer's connection from port
    `before`, the one before the target restarted; a record of the connection
    from port `after` is from after the restart."""
    problems = []
    peer = str(ipaddress.ip_address(peer))
    targets = {str(ipaddress.ip_address(target)) for target in targets}
    for index, (frame, _) in enumerate(records):
        segment = tcp_segment(frame)
        if segment is None:
            continue
        source, destination, sport, dport = segment[:4]
        if source == peer and destination in targets and dport == CAPTURE_PORT:
            port = sport
        elif source in targets and destination == peer and sport == CAPTURE_PORT:
            port = dport
        else:
            continue
        if port == after:
            problems.append("record %d is from after the restart: peer port %d" % (index, port))
        elif port != before:
            problems.append("record %d is of another connection: peer port %d" % (index, port))
    return problems


def partial_problems(kind, state, data, peer, target, snaplen, packets, loss=None):
    """Summary and problems of a capture that did not end through SIGTERM:
    "abrupt" (tcpdump killed with SIGKILL), "target_loss" (the target
    container killed while tcpdump ran) or "restart" (the target container
    restarted while tcpdump ran). Its evidence is partial: a valid header,
    complete records of the selected flow only, at most one cut final record,
    and statistics that stay unknown when tcpdump printed none. A restart's
    file holds only the connection from before the restart."""
    problems = []
    statistics = capture_statistics(state["stderr"])
    records, pcap_problems = parse_pcap(data, snaplen)
    pcap_problems, cut = cut_tail(pcap_problems)
    problems += pcap_problems
    limit = PCAP_HEADER + packets * (PCAP_RECORD + snaplen)
    if len(data) > limit:
        problems.append("%d bytes, over the bound of %d" % (len(data), limit))
    summary, flow_problems = capture_flow(records, peer, target, snaplen)
    problems += flow_problems
    summary.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), statistics=statistics,
                   byte_bound=limit, cut_tail=cut, complete="partial")
    if not records:
        problems.append("no complete record of the traffic before the %s" % {
            "abrupt": "kill", "target_loss": "loss", "restart": "restart"}[kind])
    if kind == "abrupt":
        if state["status"] != CAPTURE_KILLED:
            problems.append("tcpdump ended with %s, not %d after SIGKILL" % (state["status"], CAPTURE_KILLED))
        printed = [key for key, value in statistics.items() if value is not None]
        if printed:
            problems.append("a killed tcpdump printed statistics: " + ", ".join(printed))
    else:
        summary["loss" if kind == "target_loss" else "restart"] = loss
        if loss["interfaces"]:
            problems.append("the target's interface is still in the namespace after its container was %s"
                            % ("killed" if kind == "target_loss" else "restarted"))
        if loss["end"] == "exited" and state["status"] == 0:
            problems.append("tcpdump ended with status 0 after it lost its interface")
    if kind == "restart":
        if loss["followed"]:
            problems.append("the helper is in the namespace of the restarted target")
        problems += restart_records(records, peer, (target, loss["new_address"]), loss["before_port"],
                                    loss["after_port"])
    return summary, problems


def budget(deadline, what):
    """The seconds left before deadline; none left fails the wait."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise CheckError(what, "capture_failure")
    return left


def capture_state(capturer, base, deadline, what):
    return json.loads(docker("exec", capturer, "python3", "-c", CAPTURE_STATE, base,
                             timeout=budget(deadline, what))[1])


def start_capture(capturer, base, interface, expression, packets):
    """Start tcpdump in the background and wait for its readiness line and
    output file; a tcpdump that exits first fails with its own kind. Every
    Docker call is bounded by the time left, and readiness counts only when
    it was observed before the deadline."""
    deadline = time.monotonic() + CAPTURE_READY_TIMEOUT
    late = "tcpdump was not ready within %ds" % CAPTURE_READY_TIMEOUT
    docker("exec", "--detach", capturer, "sh", "-c", CAPTURE_WRAPPER, base, "-p", "-i", interface, "-s",
           str(CAPTURE_SNAPLEN), "-c", str(packets), "--immediate-mode", "-U", "-w", base + ".pcap", expression,
           timeout=budget(deadline, late))
    while True:
        state = capture_state(capturer, base, deadline, late)
        observed = time.monotonic()
        if state["status"] is not None:
            raise CheckError("tcpdump exited with %d before it was ready: %s" % (state["status"],
                                                                                 state["stderr"].strip()[:500]),
                             classify_capture(state["status"], state["stderr"]))
        if observed > deadline:
            raise CheckError(late + ": " + state["stderr"].strip()[:500], "capture_failure")
        if capture_ready(state["stderr"], interface, CAPTURE_SNAPLEN) and state["size"] is not None and state["pid"]:
            return state
        time.sleep(min(0.2, max(deadline - time.monotonic(), 0)))


def finish_capture(capturer, base, stop):
    """Send SIGTERM when stop is set, then wait for tcpdump's exit status.
    The first read, the signal and every later read are bounded by the time
    left, and an exit counts only when it was observed before the deadline."""
    deadline = time.monotonic() + CAPTURE_STOP_TIMEOUT
    late = "tcpdump did not exit within %ds%s" % (CAPTURE_STOP_TIMEOUT, " of SIGTERM" if stop else "")
    state = capture_state(capturer, base, deadline, late)
    if stop:
        docker("exec", capturer, "python3", "-c", CAPTURE_SIGNAL, str(state["pid"]), "SIGTERM",
               timeout=budget(deadline, late))
    while True:
        if time.monotonic() > deadline:
            raise CheckError(late, "capture_failure")
        if state["status"] is not None:
            return state
        time.sleep(min(0.2, max(deadline - time.monotonic(), 0)))
        state = capture_state(capturer, base, deadline, late)


def wait_status(capturer, base, timeout):
    """The capture's state once tcpdump has an exit status, or its last
    state, still running, when timeout has passed."""
    deadline = time.monotonic() + timeout
    late = "the capture's state was not read within %ds" % timeout
    state = capture_state(capturer, base, deadline, late)
    while state["status"] is None:
        # Expiry is tested before another poll, which could not start once
        # no time is left; a failed or blocked read still raises.
        left = deadline - time.monotonic()
        if left <= 0:
            break
        time.sleep(min(0.2, left))
        if time.monotonic() >= deadline:
            break
        state = capture_state(capturer, base, deadline, late)
    return state


def retrieve(capturer, base, directory):
    """The finished capture file. It stays out of the report directory: only
    its size, hash and decoded summary are reported."""
    local = Path(directory) / (Path(base).name + ".pcap")
    docker("cp", capturer + ":" + base + ".pcap", str(local))
    return local.read_bytes()


def exchange(peer, target_address, ports, output, source=0):
    """The peer's exchanges with target_address on each port, from the
    source port given or, with 0, from any."""
    code, text = docker("exec", peer, "python3", "-c", CAPTURE_EXCHANGE, target_address, str(CAPTURE_RESPONSE),
                        str(source), *map(str, ports), check_exit=False)
    with (output / "exchanges.log").open("a") as log:
        log.write("%s %s: %s" % (target_address, ",".join(map(str, ports)), text))
    if code:
        raise CheckError("The peer's exchange failed: " + text.strip()[:500], "checker_failure")
    return json.loads(text.strip().splitlines()[-1])


CAPTURE_STOPS = {"traffic": "SIGTERM", "empty": "SIGTERM", "bound": "packet bound", "abrupt": "SIGKILL",
                 "target_loss": "target container killed", "ipv6": "SIGTERM", "ipv6_ext": "SIGTERM",
                 "restart": "target container restarted"}
# The peer's source ports in the restart capture: its connection before the
# restart and its connection after it.
CAPTURE_RESTART_PORTS = (24000, 24001)
# The negative controls of refused_capture(), each with the kind it must fail with.
CAPTURE_REFUSALS = {"invalid_filter": "invalid_filter", "unavailable_interface": "unavailable_interface",
                    "without_net_raw": "permission_denied"}


def capture_filter(peer):
    """The selected port with the peer; with an IPv6 peer, IPv6 alone."""
    expression = "tcp port %d and host %s" % (CAPTURE_PORT, peer)
    return "ip6 and " + expression if ":" in peer else expression


def options_filter(peer):
    """The IPv6 filter of the extension-header capture: the plain selected
    flow with the peer, or a packet with the peer whose base header is
    followed by exactly one eight-byte Destination Options header (next header
    60, then TCP with length 0) and a TCP header on the selected port.
    libpcap's "tcp port" reads TCP only directly after the base header, so the
    header-bearing branch reads the fixed offsets of this one layout; a payload
    length of at least 28 covers that header and a TCP header."""
    return ("ip6 and host %s and (tcp port %d or (ip6[6] = 60 and ip6[40] = 6 and ip6[41] = 0 and ip6[4:2] >= 28"
            " and (ip6[48:2] = %d or ip6[50:2] = %d)))" % (peer, CAPTURE_PORT, CAPTURE_PORT, CAPTURE_PORT))


def run_capture(names, kind, interface, peer, target, exchanges, packets, directory, output, mac=None):
    """One capture in the target's namespace, from readiness to the decoded
    file; exchanges lists the (address, ports) that the peer uses in turn."""
    base = "/tmp/capture-" + kind
    expression = capture_filter(peer)
    result = {"interface": interface, "filter": expression, "snaplen": CAPTURE_SNAPLEN, "packets": packets,
              "stop": CAPTURE_STOPS[kind]}
    capturer = names["capturer"]
    ready = start_capture(capturer, base, interface, expression, packets)
    result["ready"] = [line for line in ready["stderr"].splitlines() if READY_LINE.fullmatch(line.strip())]
    result["exchanges"] = [item for address, ports in exchanges
                           for item in exchange(names["peer"], address, ports, output)]
    time.sleep(0.5)
    loss = None
    if kind == "abrupt":
        docker("exec", capturer, "python3", "-c", CAPTURE_SIGNAL, str(ready["pid"]), "SIGKILL",
               timeout=CAPTURE_STOP_TIMEOUT)
        state = finish_capture(capturer, base, stop=False)
    elif kind == "target_loss":
        # The target's own process ends, which takes its endpoint out of the
        # namespace that the helper joined; tcpdump keeps its file open.
        docker("kill", names["target"], timeout=CAPTURE_STOP_TIMEOUT)
        state = wait_status(capturer, base, CAPTURE_STOP_TIMEOUT)
        loss = {"end": "exited" if state["status"] is not None else "kept running"}
        loss["interfaces"] = json.loads(docker("exec", capturer, "python3", "-c", CAPTURE_INTERFACE, mac,
                                               timeout=CAPTURE_STOP_TIMEOUT)[1])
        if state["status"] is None:
            # A tcpdump that kept running is stopped as usual; its file then
            # still ends at the loss.
            state = finish_capture(capturer, base, stop=True)
    else:
        state = finish_capture(capturer, base, stop=kind != "bound")
    result.update(exit_code=state["status"], stderr=[line.strip() for line in state["stderr"].splitlines()])
    data = retrieve(capturer, base, directory)
    if kind in ("abrupt", "target_loss"):
        summary, problems = partial_problems(kind, state, data, peer, target, CAPTURE_SNAPLEN, packets, loss)
    else:
        summary, problems = capture_problems(kind, state, data, peer, target, CAPTURE_SNAPLEN, packets)
    result.update(summary=summary, problems=problems, status="failed" if problems else "passed")
    return result


def run_options_capture(names, network, interface, generator, target, directory, output):
    """The extension-header capture on the dual-stack bridge: the admitted
    generator (root with NET_RAW, never the target) sets the eight-byte
    Destination Options header on its client socket and exchanges with the
    target's IPv6 address on the selected and the excluded port, while the
    capability-free peer exchanges plainly on the selected port. The filter
    selects the generator's flow on the selected port, with or without the
    header; the judge needs the header on the client's SYN and request."""
    base = "/tmp/capture-ipv6_ext"
    inspect = json.loads(docker("container", "inspect", generator)[1])[0]["NetworkSettings"]["Networks"][network]
    address = inspect["GlobalIPv6Address"]
    if not address:
        raise CheckError("The extension-header generator has no IPv6 address")
    expression = options_filter(address)
    result = {"interface": interface, "filter": expression, "snaplen": CAPTURE_SNAPLEN, "packets": CAPTURE_PACKETS,
              "stop": CAPTURE_STOPS["ipv6_ext"], "generator": {"address": address, "variant": "net_raw_root",
                                                               "header": EXT_HEADER.hex()}}
    capturer = names["capturer"]
    code, text = docker("exec", capturer, "tcpdump", "-y", "EN10MB", "-d", expression, check_exit=False)
    if code:
        raise CheckError("The extension-header filter did not compile: " + text.strip()[:500], classify_capture(code, text))
    ready = start_capture(capturer, base, interface, expression, CAPTURE_PACKETS)
    result["ready"] = [line for line in ready["stderr"].splitlines() if READY_LINE.fullmatch(line.strip())]
    result["exchanges"] = []
    for port in (CAPTURE_PORT, CAPTURE_EXCLUDED_PORT):
        code, text = docker("exec", generator, "python3", "-c", EXT_PROBE, target, str(port), str(CAPTURE_RESPONSE),
                            EXT_HEADER.hex(), timeout=60, check_exit=False)
        with (output / "exchanges.log").open("a") as log:
            log.write("ipv6_ext %s %d: %s" % (target, port, text))
        observation = ext_observation("net_raw_root", text)
        result["exchanges"].append({"sender": "generator", "port": port, "outcome": observation["outcome"]})
        if code or observation["outcome"] != "admitted":
            raise CheckError("The generator's exchange on port %d was %s" % (port, observation.get("reason")
                                                                               or observation["outcome"]),
                             "checker_failure")
    result["exchanges"] += [dict(item, sender="peer") for item in exchange(names["peer"], target, (CAPTURE_PORT,), output)]
    time.sleep(0.5)
    state = finish_capture(capturer, base, stop=True)
    result.update(exit_code=state["status"], stderr=[line.strip() for line in state["stderr"].splitlines()])
    data = retrieve(capturer, base, directory)
    summary, problems = capture_problems("ipv6_ext", state, data, address, target, CAPTURE_SNAPLEN, CAPTURE_PACKETS)
    result.update(summary=summary, problems=problems, status="failed" if problems else "passed")
    return result


# The file-size-limit experiments (docs/EXTENSIONS.md, "Capture end-state
# experiments"): the extra bytes allowed past a verified prefix, and the
# child's SIGXFSZ disposition. Eight bytes end inside the next record header;
# sixteen plus twenty end inside its data.
LIMIT_EXPERIMENTS = {"header": {"extra": 8, "sigxfsz": "default"},
                     "body": {"extra": PCAP_RECORD + 20, "sigxfsz": "ignore"}}
# The longest supervisor output line kept, and the time for one event.
CHANNEL_LINE_LIMIT = 1 << 20
CHANNEL_EVENT_TIMEOUT = 30
# Waits until a file in the capturer stops growing for one second (at most
# ten), then prints its size and base64 bytes.
STABLE_FILE = """import base64, json, os, sys, time
path, deadline, last, since = sys.argv[1], time.monotonic() + 10, None, time.monotonic()
while time.monotonic() < deadline:
    size = os.path.getsize(path)
    if size != last:
        last, since = size, time.monotonic()
    elif time.monotonic() - since >= 1:
        with open(path, "rb") as f:
            data = f.read()
        print(json.dumps({"size": len(data), "data": base64.b64encode(data).decode()}))
        sys.exit(0)
    time.sleep(0.1)
sys.exit("the file did not stop growing")
"""


class SupervisorChannel:
    """The host side of the experiment supervisor: one `docker exec -i` whose
    standard input carries the commands and whose standard output carries one
    JSON event per line, then the receipt. Every read is bounded in time and
    length, a line counts only once its newline arrived, and every raw line
    is kept for the oracle. close() ends the exec if it still runs."""

    def __init__(self, container, config, popen=subprocess.Popen):
        import capture_experiment
        self.process = popen(["docker", *capture_experiment.supervisor_command(container, config)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.buffer, self.lines, self.eof = b"", [], False

    def send(self, command):
        try:
            self.process.stdin.write((json.dumps(command) + "\n").encode())
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise CheckError("The supervisor channel is closed: %s" % error, "channel") from error

    def _line(self, timeout):
        deadline = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            if self.eof:
                return None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CheckError("The supervisor sent no event within %ds" % timeout, "channel")
            if not select.select([self.process.stdout], [], [], remaining)[0]:
                continue
            chunk = os.read(self.process.stdout.fileno(), 65536)
            if not chunk:
                self.eof = True
            self.buffer += chunk
            if len(self.buffer) > CHANNEL_LINE_LIMIT:
                raise CheckError("A supervisor line exceeds %d bytes" % CHANNEL_LINE_LIMIT, "channel")
        line, self.buffer = self.buffer.split(b"\n", 1)
        text = line.decode("utf-8", "replace")
        self.lines.append(text)
        return text

    def event(self, timeout=CHANNEL_EVENT_TIMEOUT):
        """The next event as a dict; a disconnect, a malformed line or a line
        that is not an object raises, so no caller acts on it."""
        text = self._line(timeout)
        if text is None:
            raise CheckError("The supervisor disconnected", "channel")
        try:
            event = json.loads(text)
        except ValueError as error:
            raise CheckError("A malformed supervisor line: %.200s" % text, "channel") from error
        if not isinstance(event, dict):
            raise CheckError("A supervisor line that is not an object: %.200s" % text, "channel")
        return event

    def finish(self, timeout=CHANNEL_EVENT_TIMEOUT):
        """Close the commands and return every output line up to the end."""
        try:
            self.process.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        while self._line(max(deadline - time.monotonic(), 0.01)) is not None:
            pass
        if self.buffer:
            self.lines.append(self.buffer.decode("utf-8", "replace"))
            self.buffer = b""
        return "\n".join(self.lines) + "\n"

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()


def stable_prefix(capturer, base):
    """The capture file once it stopped growing, read inside the capturer."""
    code, text = docker("exec", capturer, "python3", "-c", STABLE_FILE, base + ".pcap", check_exit=False, timeout=30)
    if code:
        raise CheckError("The capture file did not settle: " + text.strip()[:300], "channel")
    document = json.loads(text.strip().splitlines()[-1])
    data = base64.b64decode(document["data"])
    if len(data) != document["size"]:
        raise CheckError("The capture file's size and bytes differ", "channel")
    return data


def limit_binding_problems(ack, prefix, spec):
    """Why a limit acknowledgement does not answer the one limit command for
    exactly the prefix that the host read back: limit_problems, which checks
    the acknowledgement against itself, plus its prefix, extra, bytes and
    prefix digest against the command and the verified bytes. A
    self-consistent acknowledgement of another limit releases nothing."""
    import capture_experiment as experiment
    problems = experiment.limit_problems(ack, {"sigxfsz": spec["sigxfsz"]})
    expected = {"prefix": len(prefix), "extra": spec["extra"], "bytes": len(prefix) + spec["extra"],
                "prefix_sha256": hashlib.sha256(prefix).hexdigest()}
    for key, value in expected.items():
        if ack.get(key) != value:
            problems.append("the acknowledgement's %s is %r, the command's %r" % (key, ack.get(key), value))
    return problems


def limit_experiment(names, interface, peer, target, directory, output, cut, channel=SupervisorChannel):
    """One file-size-limit experiment on the first bridge. It never raises
    and never gates: tcpdump runs under the supervisor, seed traffic fills a
    prefix that is read back and checked as whole records before the limit is
    lowered to that prefix plus the extra bytes, and only an acknowledgement
    that shows the limit applied releases the later traffic. An ambiguous or
    missing acknowledgement ends the experiment without a second limit
    command. The oracle judges the receipt and the file."""
    import capture_experiment as experiment
    spec = LIMIT_EXPERIMENTS[cut]
    base = "/tmp/capture-limit-" + cut
    record = {"cut": cut, "extra": spec["extra"], "sigxfsz": spec["sigxfsz"], "gating": False, "steps": []}
    config = experiment.supervisor_config(experiment.tcpdump_argv(base, interface, capture_filter(peer),
                                                                  CAPTURE_PACKETS), base + ".pcap", spec["sigxfsz"])
    supervisor = None
    try:
        supervisor = channel(names["capturer"], config)
        supervisor.send({"op": "wait_stderr", "contains": "listening on", "timeout": CAPTURE_READY_TIMEOUT})
        ready = supervisor.event(CAPTURE_READY_TIMEOUT + 10)
        record["steps"].append("ready" if ready.get("seen") is True else "not ready")
        if ready.get("op") != "wait_stderr" or ready.get("seen") is not True:
            raise CheckError("tcpdump did not report readiness: %s" % json.dumps(ready), "channel")
        record["seed"] = exchange(names["peer"], target, (CAPTURE_PORT,), output)
        prefix = stable_prefix(names["capturer"], base)
        records, problems = parse_pcap(prefix, CAPTURE_SNAPLEN)
        record["prefix"] = {"bytes": len(prefix), "records": len(records), "sha256": hashlib.sha256(prefix).hexdigest(),
                            "problems": problems}
        if problems or not records:
            raise CheckError("The prefix is not whole records: %s" % "; ".join(problems or ["no record"]), "channel")
        supervisor.send(experiment.limit_command(len(prefix), spec["extra"]))
        record["steps"].append("limit sent")
        ack = supervisor.event()
        refused = limit_binding_problems(ack, prefix, spec) if ack.get("op") == "limit" \
            else ["the acknowledgement is not a limit event"]
        record["acknowledgement"] = {"status": ack.get("status"), "problems": refused}
        if refused:
            raise CheckError("The limit was not acknowledged as applied: " + "; ".join(refused), "channel")
        record["steps"].append("later traffic")
        try:
            record["later"] = exchange(names["peer"], target, (CAPTURE_PORT, CAPTURE_PORT), output)
        except CheckError as error:
            # The server answers whatever tcpdump does; a failed exchange is
            # recorded, and the file still decides.
            record["later"] = {"error": str(error)[:300]}
        supervisor.send({"op": "wait_exit", "timeout": 5})
        ended = supervisor.event()
        if ended.get("exited") is not True:
            supervisor.send({"op": "signal", "name": "SIGTERM"})
            supervisor.event()
            supervisor.send({"op": "wait_exit", "timeout": CAPTURE_STOP_TIMEOUT})
            supervisor.event(CAPTURE_STOP_TIMEOUT + 10)
        receipt = experiment.read_receipt(supervisor.finish())
        record["steps"].append("receipt" if receipt else "no receipt")
        data = retrieve(names["capturer"], base, directory)
        record["assessment"] = experiment.assess(receipt, data)
    except (check.CheckError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        record["error"] = str(error)[:500]
    finally:
        if supervisor is not None:
            try:
                supervisor.close()
            except OSError as error:
                record["cleanup_error"] = str(error)[:200]
    assessment = record.get("assessment") or {}
    record["status"] = assessment.get("verdict") or "inconclusive"
    return record


# Reads, inside the capturer, how tcpdump runs (its State in /proc), and
# whether the loopback is still there and up.
LOOPBACK_STATE = """import json, sys
pid = sys.argv[1]
out = {"process": None, "lo": None}
try:
    with open("/proc/%s/status" % pid) as f:
        out["process"] = next(line.split(":", 1)[1].strip() for line in f if line.startswith("State:"))
except (OSError, StopIteration):
    pass
try:
    with open("/sys/class/net/lo/flags") as f:
        out["lo"] = {"up": bool(int(f.read(), 16) & 1)}
except (OSError, ValueError):
    pass
print(json.dumps(out))
"""
LOOPBACK_SAMPLES, LOOPBACK_INTERVAL = 3, 1.0


def loopback_judge(before, samples, state, summary, problems):
    """The kept-running loopback cohort's outcome: "kept_running" only when
    tcpdump ran and was not stopped in every sample after the target's loss,
    the namespace stayed the one from before, the target's interface was gone
    and lo stayed up, and SIGTERM then ended it with status 0 and a file of
    the loopback flow; "exited" when tcpdump ended on its own; anything else
    is "inconclusive" with its reasons."""
    reasons = []
    if not samples:
        return "inconclusive", ["no sample after the loss"]
    if any(sample["status"] is not None for sample in samples):
        return "exited", []
    for index, sample in enumerate(samples):
        process = sample.get("process") or ""
        if not process.startswith(("S", "R")):
            reasons.append("sample %d: tcpdump is %r, not running or sleeping" % (index, process))
        if sample.get("namespace") != before:
            reasons.append("sample %d: the namespace changed" % index)
        if sample.get("interfaces"):
            reasons.append("sample %d: the target's interface is still there" % index)
        if not (sample.get("lo") or {}).get("up"):
            reasons.append("sample %d: lo is not up" % index)
    if state.get("status") != 0:
        reasons.append("SIGTERM ended tcpdump with %s" % state.get("status"))
    reasons += problems
    return ("kept_running", []) if not reasons else ("inconclusive", reasons)


def loopback_observation(helper, target, run, label, directory, output):
    """The kept-running loopback cohort on a bridge of its own: tcpdump on lo
    in the target's namespace, loopback traffic from inside that namespace,
    then the target's loss. This is a diagnostic of lo, never a result for the
    target's own interface; it never raises and never gates."""
    network = "ceph-extension-check-" + run + "-lo"
    names = {role: network + "-" + role for role in ("target", "server", "capturer", "peer")}
    record = {"interface": "lo", "scope": "the loopback of the target's namespace; not the target's own interface",
              "gating": False}
    try:
        setup = capture_setup(names, network, helper, target, label, {})
        base = "/tmp/capture-loopback"
        expression = "tcp port %d and host 127.0.0.1" % CAPTURE_PORT
        ready = start_capture(names["capturer"], base, "lo", expression, CAPTURE_PACKETS)
        code, text = docker("exec", names["capturer"], "python3", "-c", CAPTURE_EXCHANGE, "127.0.0.1",
                            str(CAPTURE_RESPONSE), "0", str(CAPTURE_PORT), check_exit=False)
        if code:
            raise CheckError("The loopback exchange failed: " + text.strip()[:300])
        record["seed"] = json.loads(text.strip().splitlines()[-1])
        time.sleep(0.5)
        before = docker("exec", names["capturer"], "python3", "-c", NAMESPACE)[1].strip()
        docker("kill", names["target"], timeout=CAPTURE_STOP_TIMEOUT)
        samples = []
        for _ in range(LOOPBACK_SAMPLES):
            time.sleep(LOOPBACK_INTERVAL)
            state = capture_state(names["capturer"], base, time.monotonic() + CAPTURE_STOP_TIMEOUT, "state read")
            sample = {"status": state["status"]}
            if state["status"] is None:
                sample.update(json.loads(docker("exec", names["capturer"], "python3", "-c", LOOPBACK_STATE,
                                                str(ready["pid"]))[1]))
                sample["namespace"] = docker("exec", names["capturer"], "python3", "-c", NAMESPACE)[1].strip()
                sample["interfaces"] = json.loads(docker("exec", names["capturer"], "python3", "-c",
                                                         CAPTURE_INTERFACE, setup["mac"])[1])
            samples.append(sample)
            if state["status"] is not None:
                break
        record["samples"] = samples
        state = finish_capture(names["capturer"], base, stop=state["status"] is None)
        record.update(exit_code=state["status"], stderr=[line.strip() for line in state["stderr"].splitlines()])
        data = retrieve(names["capturer"], base, directory)
        summary, problems = capture_problems("traffic", state, data, "127.0.0.1", "127.0.0.1", CAPTURE_SNAPLEN,
                                             CAPTURE_PACKETS)
        record["summary"] = summary
        record["outcome"], record["reasons"] = loopback_judge(before, samples, state, summary, problems)
    except (check.CheckError, OSError, ValueError, KeyError, TypeError, StopIteration) as error:
        record.update(outcome="inconclusive", error=str(error)[:500])
    return record


def restart_capture(names, network, interface, peer, target, mac, directory, output, helper, label):
    """The restart capture: the peer's connection from the first restart
    port, then `docker restart` of the target while tcpdump runs, then a
    server in the restarted target's new namespace and the peer's connection
    from the second port. The helper stays in the namespace it joined and
    never follows the new generation; its file must hold only the connection
    from before the restart. Whether tcpdump exits or keeps running is
    recorded; one that keeps running is stopped with SIGTERM."""
    base = "/tmp/capture-restart"
    before, after = CAPTURE_RESTART_PORTS
    expression = capture_filter(peer)
    capturer = names["capturer"]
    result = {"interface": interface, "filter": expression, "snaplen": CAPTURE_SNAPLEN, "packets": CAPTURE_PACKETS,
              "stop": CAPTURE_STOPS["restart"]}
    old = json.loads(docker("container", "inspect", names["target"])[1])[0]
    ready = start_capture(capturer, base, interface, expression, CAPTURE_PACKETS)
    result["ready"] = [line for line in ready["stderr"].splitlines() if READY_LINE.fullmatch(line.strip())]
    result["exchanges"] = exchange(names["peer"], target, (CAPTURE_PORT,), output, source=before)
    time.sleep(0.5)
    # sleep, the target's process, ignores SIGTERM; -t 0 restarts at once.
    docker("restart", "-t", "0", names["target"], timeout=60)
    new = json.loads(docker("container", "inspect", names["target"])[1])[0]
    if not new["State"]["Running"] or new["NetworkSettings"]["SandboxID"] == old["NetworkSettings"]["SandboxID"]:
        raise CheckError("The restarted target did not run in a new network sandbox")
    endpoint = new["NetworkSettings"]["Networks"][network]
    restart = {"before_port": before, "after_port": after, "new_address": endpoint["IPAddress"]}
    # tcpdump's state once the new generation runs, before its traffic.
    restart["status_after_restart"] = capture_state(capturer, base, time.monotonic() + CAPTURE_STOP_TIMEOUT,
                                                    "the capture's state was not read after the restart")["status"]
    start_server(names["renewed"], names["target"], helper, label)
    code, text = docker("exec", names["peer"], "python3", "-c", READY, restart["new_address"], str(CAPTURE_PORT),
                        check_exit=False)
    if code:
        raise CheckError("The server in the restarted target's namespace did not answer: " + text.strip())
    namespaces = {role: docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip()
                  for role in ("capturer", "renewed")}
    restart["followed"] = namespaces["capturer"] == namespaces["renewed"]
    result["exchanges"] += exchange(names["peer"], restart["new_address"], (CAPTURE_PORT,), output, source=after)
    time.sleep(0.5)
    state = wait_status(capturer, base, CAPTURE_STOP_TIMEOUT)
    restart["end"] = "exited" if state["status"] is not None else "kept running"
    # Neither the old interface nor the new generation's is in the helper's namespace.
    restart["interfaces"] = [found for address in sorted({mac.lower(), endpoint["MacAddress"].lower()})
                             for found in json.loads(docker("exec", capturer, "python3", "-c", CAPTURE_INTERFACE,
                                                            address, timeout=CAPTURE_STOP_TIMEOUT)[1])]
    if state["status"] is None:
        state = finish_capture(capturer, base, stop=True)
    result.update(exit_code=state["status"], stderr=[line.strip() for line in state["stderr"].splitlines()])
    data = retrieve(capturer, base, directory)
    summary, problems = partial_problems("restart", state, data, peer, target, CAPTURE_SNAPLEN, CAPTURE_PACKETS,
                                         restart)
    result.update(summary=summary, problems=problems, status="failed" if problems else "passed")
    return result


def refused_capture(names, label, interface, helper):
    """Negative controls in the target's namespace: an invalid filter, an
    interface that does not exist, and a helper without NET_RAW. Each must
    fail before readiness with its own kind."""
    common = ["-p", "-s", str(CAPTURE_SNAPLEN), "-c", "1", "-w", "/tmp/refused.pcap"]
    expression = "tcp port %d" % CAPTURE_PORT
    controls = {}
    for name, arguments, expected in (
            ("invalid_filter", ["-i", interface, *common, CAPTURE_INVALID_FILTER], "invalid_filter"),
            ("unavailable_interface", ["-i", CAPTURE_MISSING_INTERFACE, *common, expression],
             "unavailable_interface")):
        code, text = docker("exec", names["capturer"], "tcpdump", *arguments, timeout=30, check_exit=False)
        controls[name] = {"expected": expected, "exit_code": code, "output": text.strip()[:500],
                          "kind": classify_capture(code, text) if code else None}
    # The capability is missing from the bounding set: the runtime refuses to
    # execute tcpdump, as in the quick check, but inside the target's namespace.
    docker("create", "--name", names["unprivileged"], "--label", label, "--pull=never",
           "--network", "container:" + names["target"], "--cap-drop=ALL", "--platform", helper["platform"],
           "--entrypoint=tcpdump", helper["image_id"], "-i", interface, *common, expression)
    refusal = exec_refusal(names["unprivileged"], timeout=30)
    if not refusal["ran"]:
        raise CheckError("The control without NET_RAW did not run: docker start exited %s, state %s: %s"
                         % (refusal["exit_code"], json.dumps(refusal["state"]), refusal["output"].strip()[:500]))
    # Only the runtime's exec refusal passes; a tcpdump that started and
    # reported a permission error of its own did run without NET_RAW.
    controls["without_net_raw"] = {"expected": "permission_denied", "exit_code": refusal["exit_code"],
                                   "output": refusal["output"].strip()[:500], "state": refusal["state"],
                                   "kind": "permission_denied" if refusal["refused"] else "not_refused"}
    for control in controls.values():
        control["status"] = "passed" if control["kind"] == control["expected"] and \
            "listening on" not in control["output"] else "failed"
    return controls


def start_server(name, target, helper, label):
    """The server in the target's namespace, without any capability."""
    docker("run", "--detach", "--label", label, "--pull=never", "--platform", helper["platform"], "--name", name,
           "--network", "container:" + target, "--cap-drop=ALL", "--entrypoint=python3", helper["image_id"], "-c",
           CAPTURE_SERVER, str(CAPTURE_RESPONSE), str(CAPTURE_PORT), str(CAPTURE_EXCLUDED_PORT))


def capture_setup(names, network, helper, target, label, record, dual_stack=False):
    """Create the private bridge (dual-stack when asked) with a target, a
    server and the capturing helper in its namespace and a peer, check the
    helper's user, the namespaces and the target's interface, and wait for
    the server on every family. The facts go into record; the target's and
    the peer's addresses by family are returned with the interface's name and
    the target's MAC address."""
    common = ["--detach", "--label", label, "--pull=never", "--platform", helper["platform"]]
    docker("network", "create", "--internal", *(["--ipv6"] if dual_stack else []), "--label", label, network)
    docker("run", "--detach", "--label", label, "--pull=never", "--platform", target["platform"],
           "--name", names["target"], "--network", network, "--entrypoint=sleep", target["image_id"], "infinity")
    endpoint = json.loads(docker("container", "inspect", names["target"])[1])[0]["NetworkSettings"]["Networks"][network]
    start_server(names["server"], names["target"], helper, label)
    docker("run", *common, "--name", names["peer"], "--network", network, "--cap-drop=ALL",
           "--entrypoint=sleep", helper["image_id"], "infinity")
    # The image's own user, with NET_RAW alone and nothing else.
    docker("run", *common, "--name", names["capturer"], "--network", "container:" + names["target"], "--cap-drop=ALL",
           "--cap-add=NET_RAW", "--entrypoint=sleep", helper["image_id"], "infinity")
    uid, euid = json.loads(docker("exec", names["capturer"], "python3", "-c", CAPTURE_UID)[1])
    record["capturer"] = {"uid": uid, "euid": euid, "caps": ["NET_RAW"]}
    if 0 in (uid, euid):
        raise CheckError("The capturing helper runs as root", "image_unsupported")
    namespaces = {role: docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip()
                  for role in ("server", "capturer", "peer")}
    if namespaces["server"] != namespaces["capturer"] or namespaces["peer"] == namespaces["capturer"]:
        raise CheckError("The helpers are not in the expected namespaces: " + json.dumps(namespaces))
    found = json.loads(docker("exec", names["capturer"], "python3", "-c", CAPTURE_INTERFACE,
                              endpoint["MacAddress"])[1])
    if len(found) != 1:
        raise CheckError("Expected one interface with %s, found %s" % (endpoint["MacAddress"], json.dumps(found)))
    peer = json.loads(docker("container", "inspect", names["peer"])[1])[0]["NetworkSettings"]["Networks"][network]
    addresses = {"target": {4: endpoint["IPAddress"]}, "peer": {4: peer["IPAddress"]}}
    record.update(interface=dict(found[0], address=endpoint["IPAddress"]), peer_address=peer["IPAddress"])
    if dual_stack:
        addresses["target"][6], addresses["peer"][6] = endpoint["GlobalIPv6Address"], peer["GlobalIPv6Address"]
        if not addresses["target"][6] or not addresses["peer"][6]:
            raise CheckError("The dual-stack network gave the target or the peer no IPv6 address")
        record["addresses"] = {role: {"ipv%d" % family: address for family, address in by_family.items()}
                               for role, by_family in addresses.items()}
    for family in sorted(addresses["target"]):
        for port in (CAPTURE_PORT, CAPTURE_EXCLUDED_PORT):
            code, text = docker("exec", names["peer"], "python3", "-c", READY, addresses["target"][family], str(port),
                                check_exit=False)
            if code:
                raise CheckError("The server in the target's namespace did not answer: " + text.strip())
    return dict(addresses, interface=found[0]["name"], mac=endpoint["MacAddress"])


def compile_filter(capturer, peer):
    code, text = docker("exec", capturer, "tcpdump", "-y", "EN10MB", "-d", capture_filter(peer), check_exit=False)
    if code:
        raise CheckError("The filter did not compile: " + text.strip()[:500], classify_capture(code, text))


# The generator-admission probe for a later IPv6 extension-header capture. It
# only observes and never gates: the sender of the proposed flow must set one
# eight-byte Destination Options header (TCP next header, length 0, PadN of
# four zero bytes) with IPV6_DSTOPTS, which Linux allows only with CAP_NET_RAW
# in the network namespace's user namespace (ipv6_set_opt_hdr in
# net/ipv6/ipv6_sockglue.c), and read it back byte for byte. Emission on the
# wire is not observed here.
EXT_HEADER = bytes([6, 0, 1, 4, 0, 0, 0, 0])
EXT_OPTION = 59  # IPV6_DSTOPTS in include/uapi/linux/in6.h
CAP_NET_RAW = 13
# Each generator variant: its capabilities and user, over what the peer
# already is. capability_free is the peer of the capture scenario itself.
EXT_VARIANTS = {"capability_free": [], "net_raw_user": ["--cap-add=NET_RAW"],
                "net_raw_root": ["--user=0:0", "--cap-add=NET_RAW"]}
EXT_OUTCOMES = ("refused", "set_failed", "readback_mismatch", "exchange_incomplete", "admitted", "inconclusive")

# Runs in a generator: argv is the target's IPv6 address, the port, the answer
# size and the header in hex. It sets the header on a fresh TCP socket, reads
# it back, and only if the set succeeded completes the request and answer.
EXT_PROBE = """import errno, json, os, socket, sys
host, port, size, header = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), bytes.fromhex(sys.argv[4])
option = getattr(socket, "IPV6_DSTOPTS", 59)
caps = {}
with open("/proc/self/status") as f:
    for line in f:
        key, _, value = line.partition(":")
        if key in ("CapEff", "CapPrm", "CapBnd"):
            caps[key] = value.strip()
out = {"uid": os.getuid(), "euid": os.geteuid(), "caps": caps, "set": None, "readback": None, "exchange": None}
s = socket.socket(socket.AF_INET6)
try:
    s.setsockopt(socket.IPPROTO_IPV6, option, header)
    out["set"] = {"ok": True, "errno": None, "name": None}
except OSError as error:
    out["set"] = {"ok": False, "errno": error.errno, "name": errno.errorcode.get(error.errno)}
if out["set"]["ok"]:
    out["readback"] = s.getsockopt(socket.IPPROTO_IPV6, option, 64).hex()
    token = b"capture-response-%d-" % port
    try:
        s.settimeout(10)
        s.connect((host, port))
        s.sendall(b"capture-request-%d\\n" % port)
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        out["exchange"] = {"received": len(data), "complete": data == (token * (size // len(token) + 1))[:size],
                           "error": None}
    except OSError as error:
        out["exchange"] = {"received": 0, "complete": False, "error": str(error.strerror or error)}
s.close()
print(json.dumps(out))
"""
HEX = re.compile(r"(?:[0-9a-f]{2})*")
CAPS = re.compile(r"[0-9a-f]{16}")


def whole(value):
    return type(value) is int and value >= 0


def ext_observation(variant, text, size=CAPTURE_RESPONSE, header=EXT_HEADER):
    """Classify one generator's output. Only a well-formed record decodes into
    an outcome; a missing, null or wrong-typed field, an unknown key or a
    record that contradicts itself is inconclusive and carries no evidence."""
    def inconclusive(reason):
        return {"variant": variant, "outcome": "inconclusive", "reason": reason}

    # The whole output must be exactly one JSON document: noise before or
    # after it, or a second record, leaves the observation inconclusive.
    try:
        raw = json.loads(text.strip()) if isinstance(text, str) else None
    except ValueError:
        return inconclusive("the output is not exactly one JSON record")
    if not isinstance(raw, dict) or set(raw) != {"uid", "euid", "caps", "set", "readback", "exchange"}:
        return inconclusive("unexpected record keys")
    caps, option, readback, exchange = raw["caps"], raw["set"], raw["readback"], raw["exchange"]
    if not whole(raw["uid"]) or not whole(raw["euid"]):
        return inconclusive("uid or euid is not a whole number")
    if not isinstance(caps, dict) or set(caps) != {"CapEff", "CapPrm", "CapBnd"} or \
            not all(isinstance(value, str) and CAPS.fullmatch(value) for value in caps.values()):
        return inconclusive("capability sets are not 64-bit hex")
    if not isinstance(option, dict) or set(option) != {"ok", "errno", "name"} or type(option["ok"]) is not bool:
        return inconclusive("set record is malformed")
    if option["ok"] and (option["errno"] is not None or option["name"] is not None) or \
            not option["ok"] and (not whole(option["errno"]) or option["errno"] == 0 or
                                  not (option["name"] is None or isinstance(option["name"], str))):
        return inconclusive("set record is malformed")
    if readback is not None and (not isinstance(readback, str) or not HEX.fullmatch(readback)):
        return inconclusive("readback is not hex")
    if exchange is not None:
        if not isinstance(exchange, dict) or set(exchange) != {"received", "complete", "error"} or \
                not whole(exchange["received"]) or type(exchange["complete"]) is not bool or \
                not (exchange["error"] is None or isinstance(exchange["error"], str)):
            return inconclusive("exchange record is malformed")
        if exchange["complete"] and (exchange["received"] != size or exchange["error"] is not None):
            return inconclusive("exchange claims completion with another size or an error")
    if not option["ok"] and (readback is not None or exchange is not None):
        return inconclusive("readback or exchange after a refused set")
    if option["ok"] and (readback is None or exchange is None):
        return inconclusive("the set succeeded without both a readback and an exchange")
    net_raw = bool(int(caps["CapEff"], 16) >> CAP_NET_RAW & 1)
    record = {"variant": variant, "uid": raw["uid"], "euid": raw["euid"], "caps": caps, "net_raw_effective": net_raw,
              "set": option, "readback": readback, "exchange": exchange}
    if variant == "capability_free" and net_raw:
        return inconclusive("the capability-free sender holds CAP_NET_RAW")
    if not option["ok"]:
        # EPERM from the kernel's CAP_NET_RAW check is a refusal; it is
        # consistent only with a generator that lacks the capability.
        if option["errno"] == errno.EPERM:
            if net_raw:
                return inconclusive("EPERM although CAP_NET_RAW is effective")
            return dict(record, outcome="refused")
        return dict(record, outcome="set_failed")
    if not net_raw:
        return inconclusive("the set succeeded although CAP_NET_RAW is not effective")
    if readback != header.hex():
        return dict(record, outcome="readback_mismatch")
    if exchange["complete"]:
        return dict(record, outcome="admitted")
    return dict(record, outcome="exchange_incomplete")


def ext_summary(observations):
    """What the observations establish; unknown (None) when the capability-free
    refusal or an admitted generator is not conclusive."""
    outcomes = {name: observation.get("outcome") for name, observation in observations.items()}
    conclusive = outcomes and "inconclusive" not in outcomes.values() and set(outcomes) == set(EXT_VARIANTS)
    return {"capability_free_refused": outcomes.get("capability_free") == "refused" if conclusive else None,
            "admitted": sorted(name for name, outcome in outcomes.items() if outcome == "admitted")
            if conclusive else None}


def generator_probe(names, network, helper, label, target):
    """Observe, on the dual-stack bridge, whether the capability-free peer and
    two admitted generators can set the header and complete an exchange with
    the target's IPv6 address. Never raises for a Docker or probe failure and
    never fails the scenario: the record is an observation, and a failure to
    observe leaves it inconclusive."""
    record = {"gating": False, "header": EXT_HEADER.hex(), "address": target, "port": CAPTURE_PORT,
              "scope": "setsockopt, readback and a TCP exchange only; emission on the wire is not observed",
              "variants": {}}
    try:
        for variant, options in EXT_VARIANTS.items():
            container = names["peer"] if variant == "capability_free" else names[variant]
            if variant != "capability_free":
                docker("run", "--detach", "--label", label, "--pull=never", "--platform", helper["platform"],
                       "--name", container, "--network", network, "--cap-drop=ALL", *options,
                       "--entrypoint=sleep", helper["image_id"], "infinity")
            code, text = docker("exec", container, "python3", "-c", EXT_PROBE, target, str(CAPTURE_PORT),
                                str(CAPTURE_RESPONSE), EXT_HEADER.hex(), timeout=60, check_exit=False)
            observation = ext_observation(variant, text)
            if observation["outcome"] != "inconclusive" and code:
                observation = {"variant": variant, "outcome": "inconclusive", "reason": "the probe exited %d" % code}
            record["variants"][variant] = observation
    except (check.CheckError, OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError) as error:
        record["error"] = str(error)[:500]
    record["summary"] = ext_summary(record["variants"])
    record["status"] = "observed" if record["summary"]["capability_free_refused"] is not None else "inconclusive"
    return record


def capture_scenario(helper, target, run, output, experiments=False):
    """Capture between a peer and a container of the target image on a
    private bridge, from a helper in the target's namespace; then the
    negative controls and the target's loss. Then, on a dual-stack bridge
    with a second target, an IPv6 capture and the target's restart. Finally
    remove every owned container and both networks."""
    label = LABEL + "=" + run
    network = "ceph-extension-check-" + run
    names = {role: network + "-" + role for role in ("target", "server", "capturer", "peer", "unprivileged")}
    # The dual-stack bridge's own containers; renewed serves in the restarted target.
    dual_network = network + "-dual"
    dual = {role: network + "-" + role + "6" for role in ("target", "server", "capturer", "peer", "renewed")}
    dual.update({variant: network + "-" + variant.replace("_", "") + "6" for variant in EXT_VARIANTS
                 if variant != "capability_free"})
    result = {"reference": target["reference"], "image_id": target["image_id"], "helper_image_id": helper["image_id"],
              "platform": helper["platform"], "status": "running", "stage": "setup"}
    output.mkdir()
    directory = tempfile.mkdtemp(prefix="capture-")
    try:
        setup = capture_setup(names, network, helper, target, label, result)
        interface, target_address, peer_address = setup["interface"], setup["target"][4], setup["peer"][4]
        compile_filter(names["capturer"], peer_address)
        result["captures"] = {}
        for kind, ports, packets in (("traffic", (CAPTURE_PORT, CAPTURE_EXCLUDED_PORT), CAPTURE_PACKETS),
                                     ("empty", (CAPTURE_EXCLUDED_PORT,), CAPTURE_PACKETS),
                                     ("bound", (CAPTURE_PORT,), CAPTURE_BOUND),
                                     ("abrupt", (CAPTURE_PORT,), CAPTURE_PACKETS)):
            result["stage"] = "capture:" + kind
            result["captures"][kind] = run_capture(names, kind, interface, peer_address, target_address,
                                                   [(target_address, ports)], packets, directory, output)
            if result["captures"][kind]["status"] != "passed":
                raise CheckError("The %s capture failed: %s" % (kind, "; ".join(result["captures"][kind]["problems"])),
                                 "capture_failure")
        if experiments:
            # Observations that never gate: the file-size-limit experiments.
            result["stage"] = "experiments:limit"
            result["experiments"] = {"limit": {cut: limit_experiment(names, interface, peer_address, target_address,
                                                                     directory, output, cut)
                                               for cut in LIMIT_EXPERIMENTS}}
        result["stage"] = "refusals"
        result["refusals"] = refused_capture(names, label, interface, helper)
        failed = [name for name, control in result["refusals"].items() if control["status"] != "passed"]
        if failed:
            raise CheckError("Negative controls did not fail as expected: " + ", ".join(failed), "capture_failure")
        # Last on this bridge, because it ends the target: the capture loses
        # its interface while tcpdump runs.
        result["stage"] = "capture:target_loss"
        result["captures"]["target_loss"] = run_capture(names, "target_loss", interface, peer_address, target_address,
                                                        [(target_address, (CAPTURE_PORT,))], CAPTURE_PACKETS,
                                                        directory, output, setup["mac"])
        if result["captures"]["target_loss"]["status"] != "passed":
            raise CheckError("The target_loss capture failed: "
                             + "; ".join(result["captures"]["target_loss"]["problems"]), "capture_failure")
        # A second target on a dual-stack bridge: the IPv6 flow is selected
        # while the peer also uses the excluded port over IPv6 and the
        # selected port over IPv4.
        result["stage"] = "setup:dual_stack"
        result["dual_stack"] = {}
        dual_setup = capture_setup(dual, dual_network, helper, target, label, result["dual_stack"], dual_stack=True)
        target4, target6 = dual_setup["target"][4], dual_setup["target"][6]
        peer4, peer6 = dual_setup["peer"][4], dual_setup["peer"][6]
        for peer in (peer6, peer4):
            compile_filter(dual["capturer"], peer)
        result["stage"] = "capture:ipv6"
        result["captures"]["ipv6"] = run_capture(dual, "ipv6", dual_setup["interface"], peer6, target6,
                                                 [(target6, (CAPTURE_PORT, CAPTURE_EXCLUDED_PORT)),
                                                  (target4, (CAPTURE_PORT,))], CAPTURE_PACKETS, directory, output)
        if result["captures"]["ipv6"]["status"] != "passed":
            raise CheckError("The ipv6 capture failed: " + "; ".join(result["captures"]["ipv6"]["problems"]),
                             "capture_failure")
        # An observation that never gates: whether the IPv6 extension-header
        # flow's sender can be admitted. It leaves the captures and their
        # publication gate as they are.
        result["stage"] = "probe:ipv6_extension_generator"
        result["ipv6_extension_probe"] = generator_probe(dual, dual_network, helper, label, target6)
        # The extension-header flow, from the generator that the probe
        # admitted; a generator that was not admitted fails the capture.
        result["stage"] = "capture:ipv6_ext"
        root = result["ipv6_extension_probe"]["variants"].get("net_raw_root") or {}
        if root.get("outcome") != "admitted":
            raise CheckError("The root NET_RAW generator was not admitted: " + json.dumps(root or None),
                             "capture_failure")
        result["captures"]["ipv6_ext"] = run_options_capture(dual, dual_network, dual_setup["interface"],
                                                             dual["net_raw_root"], target6, directory, output)
        if result["captures"]["ipv6_ext"]["status"] != "passed":
            raise CheckError("The ipv6_ext capture failed: " + "; ".join(result["captures"]["ipv6_ext"]["problems"]),
                             "capture_failure")
        # Last on the dual-stack bridge, because it moves the target into a
        # new namespace.
        result["stage"] = "capture:restart"
        result["captures"]["restart"] = restart_capture(dual, dual_network, dual_setup["interface"], peer4, target4,
                                                        dual_setup["mac"], directory, output, helper, label)
        if result["captures"]["restart"]["status"] != "passed":
            raise CheckError("The restart capture failed: " + "; ".join(result["captures"]["restart"]["problems"]),
                             "capture_failure")
        if experiments:
            result["stage"] = "experiments:loopback"
            result["experiments"]["kept_running_loopback"] = loopback_observation(helper, target, run, label,
                                                                                   directory, output)
        del result["stage"]
        result["status"] = "passed"
    except (check.CheckError, KeyError, ValueError, TypeError) as error:
        result.update(status="failed", error=str(error), failure_stage=result["stage"],
                      failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        shutil.rmtree(directory, ignore_errors=True)
        result["cleanup"] = cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
            result.setdefault("failure_kind", "checker_failure")
            result.setdefault("failure_stage", "cleanup")
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def run_cleanup(errors, *command):
    """One cleanup command; its failure is recorded, not raised."""
    try:
        code, text = docker(*command, check_exit=False)
    except check.CheckError as error:
        errors.append(str(error))
        return None
    if code:
        errors.append(text.strip() or "docker " + " ".join(command) + " failed")
        return None
    return text


def remove_container(container):
    errors = []
    run_cleanup(errors, "rm", "--force", container)
    remaining = run_cleanup(errors, "ps", "--all", "--quiet", "--filter", "name=^" + container + "$")
    passed = remaining is not None and not remaining.split()
    return {"status": "passed" if passed else "failed", "container": container, "errors": errors}


def cleanup(label, output):
    """Remove every container and network of one scenario; report leftovers.
    Cleanup passes only when the final inventories succeed and are empty."""
    errors = []
    containers = run_cleanup(errors, "ps", "--all", "--quiet", "--filter", "label=" + label)
    if containers and containers.split():
        run_cleanup(errors, "rm", "--force", *containers.split())
    networks = run_cleanup(errors, "network", "ls", "--quiet", "--filter", "label=" + label)
    if networks and networks.split():
        run_cleanup(errors, "network", "rm", *networks.split())
    containers = run_cleanup(errors, "ps", "--all", "--quiet", "--filter", "label=" + label)
    networks = run_cleanup(errors, "network", "ls", "--quiet", "--filter", "label=" + label)
    leftovers = (containers or "").split() + (networks or "").split()
    passed = containers is not None and networks is not None and not leftovers
    return {"status": "passed" if passed else "failed", "leftovers": leftovers, "errors": errors}


def environment():
    info = json.loads(docker("info", "--format", "{{json .}}")[1])
    return {key: info.get(key) for key in ("ServerVersion", "OperatingSystem", "OSType", "Architecture",
                                            "KernelVersion")}


def checker_sha256():
    digest = hashlib.sha256(Path(__file__).read_bytes())
    for extension in sorted(EXTENSIONS):
        digest.update(EXTENSIONS[extension]["probe"].read_bytes())
    return digest.hexdigest()


def save(output, report):
    (output / "extension-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


def rate_profile(args, image, report, output):
    """The optional bandwidth profile, after the baseline contract passed:
    the parser's outcome, then the kernel and each target's scenario. Its
    failure fails the check with its own kind, and records the stage."""
    rate = report["rate"]
    rate.update(rate_bit=args.rate_kbit * 1000, queue_limit=DEFAULT_QUEUE_LIMIT)
    stage = "parser"
    if rate["parser"]["status"] == "passed" and args.functional:
        print("Checking netem's rate and queue limit on this engine's kernel", flush=True)
        rate["kernel"] = rate_kernel(image, output)
        save(output, report)
        stage = "kernel"
        if rate["kernel"]["status"] == "passed":
            stage = "targets"
            rate["targets"] = {}
            for reference in args.target:
                target = check.inspect_image(reference, args.platform)
                print("Limiting the selected peers of a container of %s to %d kbit/s" % (reference, args.rate_kbit),
                      flush=True)
                run = uuid.uuid4().hex[:12]
                rate["targets"][reference] = rate_scenario(image, target, run, rate["rate_bit"], output / ("rate-" + run))
                save(output, report)
    if stage == "targets":
        failed = [reference for reference, result in rate["targets"].items() if result["status"] != "passed"]
        if failed:
            rate.update(status="failed", stage=stage, failure_kind="runtime_failure",
                        error="The rate scenario failed for: " + ", ".join(failed))
        else:
            rate["status"] = "passed"
    elif rate[stage]["status"] != "passed":
        rate.update(status="failed", stage=stage, failure_kind=rate[stage]["failure_kind"], error=rate[stage]["error"])
    else:
        rate["status"] = "passed"
    rate["scope"] = "functional" if args.functional else "parser"
    save(output, report)
    if rate["status"] != "passed":
        return CheckError("The rate profile failed at the %s stage: %s" % (rate["stage"], rate["error"]),
                          rate["failure_kind"])
    return None


def faults_profile(args, image, report, output):
    """The optional packet-fault profile, after the baseline contract
    passed: the parser's outcome, then the kernel and each target's
    scenario. Returns its failure, with its own kind and the stage."""
    faults = report["packet_faults"]
    faults.update(effects={name: {key: spec[key] for key in ("netem", "faults", "gap", "delay_ms", "rate_bit",
                                                              "counters")}
                           for name, spec in FAULT_EFFECTS.items()},
                  unsupported=dict(FAULT_UNSUPPORTED))
    stage = "parser"
    if faults["parser"]["status"] == "passed" and args.functional:
        print("Checking netem's packet faults on this engine's kernel", flush=True)
        faults["kernel"] = faults_kernel(image, output)
        save(output, report)
        stage = "kernel"
        if faults["kernel"]["status"] == "passed":
            stage = "targets"
            faults["targets"] = {}
            for reference in args.target:
                target = check.inspect_image(reference, args.platform)
                print("Reordering, duplicating and corrupting the selected peers of a container of " + reference,
                      flush=True)
                run = uuid.uuid4().hex[:12]
                faults["targets"][reference] = fault_scenario(image, target, run, output / ("faults-" + run))
                save(output, report)
    if stage == "targets":
        failed = [reference for reference, result in faults["targets"].items() if result["status"] != "passed"]
        if failed:
            kinds = {faults["targets"][reference].get("failure_kind", "runtime_failure") for reference in failed}
            faults.update(status="failed", stage=stage,
                          failure_kind=kinds.pop() if len(kinds) == 1 else "runtime_failure",
                          error="The packet-fault scenario failed for: " + ", ".join(failed))
        else:
            faults["status"] = "passed"
    elif faults[stage]["status"] != "passed":
        faults.update(status="failed", stage=stage, failure_kind=faults[stage]["failure_kind"],
                      error=faults[stage]["error"])
    else:
        faults["status"] = "passed"
    faults["scope"] = "functional" if args.functional else "parser"
    save(output, report)
    if faults["status"] != "passed":
        return CheckError("The packet-fault profile failed at the %s stage: %s" % (faults["stage"], faults["error"]),
                          faults["failure_kind"])
    return None


def clock_contract(args, image, report, output):
    """The clock helper's quick check, then the load check in each target.
    Failures raise; main() records them."""
    interposer = clock_quick(image, args, output)
    save(output, report)
    if image["cleanup"]["status"] != "passed":
        raise CheckError("Could not remove the quick check container: " + "; ".join(image["cleanup"]["errors"]),
                         "checker_failure")
    if interposer is None:
        raise CheckError("The image does not meet the clock contract; see quick.log", "image_unsupported")
    for reference in args.target:
        target = check.inspect_image(reference, args.platform)
        if target["platform"] != image["platform"]:
            raise CheckError("The target and the helper must use one platform: " + reference)
        print("Loading the interposer in a container of " + reference, flush=True)
        run = uuid.uuid4().hex[:12]
        report["targets"][reference] = clock_load(image, target, run, interposer, args.probe_timeout,
                                                  output / ("load-" + run))
        save(output, report)
    failed = [reference for reference, result in report["targets"].items() if result["status"] != "passed"]
    if failed:
        kinds = {report["targets"][reference].get("failure_kind", "load_failure") for reference in failed}
        raise CheckError("The load check failed for: " + ", ".join(failed),
                         kinds.pop() if len(kinds) == 1 else "load_failure")
    report["status"] = "passed"


def main(argv=None):
    args = arguments(argv)
    output = (args.output_dir or Path("artifacts") / ("extension-check-" + uuid.uuid4().hex)).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise CheckError("Output directory must be empty: " + str(output))
    report = {"schema": 1, "extension": args.extension, "contract": EXTENSIONS[args.extension]["contract"],
              "level": "functional" if args.functional else "quick", "status": "running",
              "started_at": datetime.now(timezone.utc).isoformat(), "checker_sha256": checker_sha256(),
              "delay_ms": args.delay_ms, "targets": {}}
    if args.rate:
        report["rate"] = {"status": "pending"}
    if args.packet_faults:
        report["packet_faults"] = {"status": "pending"}
    save(output, report)
    try:
        image = check.inspect_image(args.image, args.platform)
        metadata = json.loads(docker("image", "inspect", image["image_id"])[1])[0]
        labels = (metadata.get("Config") or {}).get("Labels") or {}
        image["labels"] = {key: value for key, value in labels.items() if key.startswith("io.ceph-testcontainers.")}
        report["image"] = image
        print("Checking the " + args.extension + " contract: " + args.image, flush=True)
        if args.extension == "clock":
            clock_contract(args, image, report, output)
            return 0 if report["status"] == "passed" else 1
        probe(args.extension, image, args, output)
        save(output, report)
        if args.extension == "capture" and image["status"] == "passed":
            refusal = capture_refusal(image, output)
            image["checks"].append(refusal)
            save(output, report)
            if refusal.get("failure_kind") == "checker_failure":
                raise CheckError("Could not run the refusal check: " + refusal.get("error", "cleanup failed"),
                                 "checker_failure")
            if refusal["status"] != "passed":
                image["status"] = "failed"
        if image["status"] != "passed":
            raise CheckError("The image does not meet the " + args.extension + " contract; see quick.log",
                             "image_unsupported")
        if image["cleanup"]["status"] != "passed":
            raise CheckError("Could not remove the quick probe container: " + "; ".join(image["cleanup"]["errors"]),
                             "checker_failure")
        if args.rate:
            # The image's parser alone decides this; the kernel comes later,
            # and only after the parser passed.
            print("Checking that tc parses netem's rate and queue limit", flush=True)
            report["rate"] = {"status": "running", "parser": rate_parser(image, output)}
            save(output, report)
        if args.packet_faults:
            print("Checking that tc parses netem's reorder, duplicate and corrupt with correlations", flush=True)
            report["packet_faults"] = {"status": "running", "parser": faults_parser(image, output)}
            save(output, report)
        if args.functional and args.extension == "capture":
            report["environment"] = environment()
            for reference in args.target:
                target = check.inspect_image(reference, args.platform)
                if target["platform"] != image["platform"]:
                    raise CheckError("The target and the helper must use one platform: " + reference)
                print("Capturing in the namespace of a container of " + reference, flush=True)
                run = uuid.uuid4().hex[:12]
                report["targets"][reference] = capture_scenario(image, target, run, output / ("capture-" + run),
                                                                experiments=args.capture_experiments)
                save(output, report)
            failed = [reference for reference, result in report["targets"].items() if result["status"] != "passed"]
            if failed:
                kinds = {report["targets"][reference].get("failure_kind", "capture_failure") for reference in failed}
                raise CheckError("The capture scenario failed for: " + ", ".join(failed),
                                 kinds.pop() if len(kinds) == 1 else "capture_failure")
        elif args.functional:
            report["environment"] = environment()
            print("Checking netem on this engine's kernel", flush=True)
            report["kernel"] = kernel(image, output)
            save(output, report)
            if report["kernel"]["status"] != "passed":
                raise CheckError("netem does not work on this engine: " + report["kernel"]["error"],
                                 report["kernel"]["failure_kind"])
            for reference in args.target:
                target = check.inspect_image(reference, args.platform)
                if target["platform"] != image["platform"]:
                    raise CheckError("The target and the helper must use one platform: " + reference)
                print("Delaying a container of " + reference, flush=True)
                run = uuid.uuid4().hex[:12]
                report["targets"][reference] = delay_scenario(image, target, run, args.delay_ms,
                                                              output / ("target-" + run))
                save(output, report)
            failed = [reference for reference, result in report["targets"].items() if result["status"] != "passed"]
            if failed:
                raise CheckError("The delay scenario failed for: " + ", ".join(failed), "runtime_failure")
            for profile in args.selector:
                report.setdefault("selectors", {})[profile] = {}
                for reference in args.target:
                    target = check.inspect_image(reference, args.platform)
                    print("Checking the " + profile + " selector in a container of " + reference, flush=True)
                    run = uuid.uuid4().hex[:12]
                    report["selectors"][profile][reference] = selector_scenario(
                        image, target, run, profile, args.delay_ms, output / ("selector-" + run))
                    save(output, report)
            failed = [profile + " " + reference for profile, results in report.get("selectors", {}).items()
                      for reference, result in results.items() if result["status"] != "passed"]
            if failed:
                raise CheckError("The selector scenario failed for: " + ", ".join(failed), "runtime_failure")
        # Each optional profile runs and is reported on its own; the first
        # failure fails the check.
        failures = [profile(args, image, report, output) for selected, profile in
                    ((args.rate, rate_profile), (args.packet_faults, faults_profile)) if selected]
        failures = [failure for failure in failures if failure]
        if failures:
            raise failures[0]
        report["status"] = "passed"
    except (check.CheckError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        report.update(status="failed", error=str(error) or type(error).__name__,
                      failure_kind=getattr(error, "kind", "checker_failure"))
        print(report["error"], file=sys.stderr)
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        save(output, report)
        print("Extension check: " + report["status"], flush=True)
        print("Report: " + str(output / "extension-report.json"), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (check.CheckError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
