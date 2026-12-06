"""The packet-capture helper's checks: the quick refusal without NET_RAW and
the functional capture scenario (docs/EXTENSIONS.md).

A capturing helper joins a target container's namespace on a private bridge
as the image's own user with NET_RAW alone. The scenario judges the
readiness line, the selected flow in both directions without an excluded
flow, each stop, the packet bound, the refusals and the target's loss and
restart from the pcap files and tcpdump's own output.
"""
import base64
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import shutil
import struct
import subprocess
import tempfile
import time
import uuid

import check
import extension_runtime as runtime
from extension_runtime import CheckError, LABEL, NAMESPACE, READY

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
    code, text = runtime.docker("start", "--attach", container, timeout=timeout, check_exit=False)
    state = json.loads(runtime.docker("container", "inspect", "--format", "{{json .State}}", container,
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
        runtime.docker("create", "--name", container, "--label", LABEL + "=quick", "--pull=never", "--network=none",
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
        result["cleanup"] = runtime.remove_container(container)
        if result["cleanup"]["status"] != "passed":
            result.update(status="failed", failure_kind="checker_failure")
    return result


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
    return json.loads(runtime.docker("exec", capturer, "python3", "-c", CAPTURE_STATE, base,
                             timeout=budget(deadline, what))[1])


def start_capture(capturer, base, interface, expression, packets):
    """Start tcpdump in the background and wait for its readiness line and
    output file; a tcpdump that exits first fails with its own kind. Every
    Docker call is bounded by the time left, and readiness counts only when
    it was observed before the deadline."""
    deadline = time.monotonic() + CAPTURE_READY_TIMEOUT
    late = "tcpdump was not ready within %ds" % CAPTURE_READY_TIMEOUT
    runtime.docker("exec", "--detach", capturer, "sh", "-c", CAPTURE_WRAPPER, base, "-p", "-i", interface, "-s",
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
        runtime.docker("exec", capturer, "python3", "-c", CAPTURE_SIGNAL, str(state["pid"]), "SIGTERM",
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
    runtime.docker("cp", capturer + ":" + base + ".pcap", str(local))
    return local.read_bytes()


def exchange(peer, target_address, ports, output, source=0):
    """The peer's exchanges with target_address on each port, from the
    source port given or, with 0, from any."""
    code, text = runtime.docker("exec", peer, "python3", "-c", CAPTURE_EXCHANGE, target_address, str(CAPTURE_RESPONSE),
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
        runtime.docker("exec", capturer, "python3", "-c", CAPTURE_SIGNAL, str(ready["pid"]), "SIGKILL",
               timeout=CAPTURE_STOP_TIMEOUT)
        state = finish_capture(capturer, base, stop=False)
    elif kind == "target_loss":
        # The target's own process ends, which takes its endpoint out of the
        # namespace that the helper joined; tcpdump keeps its file open.
        runtime.docker("kill", names["target"], timeout=CAPTURE_STOP_TIMEOUT)
        state = wait_status(capturer, base, CAPTURE_STOP_TIMEOUT)
        loss = {"end": "exited" if state["status"] is not None else "kept running"}
        loss["interfaces"] = json.loads(runtime.docker("exec", capturer, "python3", "-c", CAPTURE_INTERFACE, mac,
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
    inspect = json.loads(runtime.docker("container", "inspect", generator)[1])[0]["NetworkSettings"]["Networks"][network]
    address = inspect["GlobalIPv6Address"]
    if not address:
        raise CheckError("The extension-header generator has no IPv6 address")
    expression = options_filter(address)
    result = {"interface": interface, "filter": expression, "snaplen": CAPTURE_SNAPLEN, "packets": CAPTURE_PACKETS,
              "stop": CAPTURE_STOPS["ipv6_ext"], "generator": {"address": address, "variant": "net_raw_root",
                                                               "header": EXT_HEADER.hex()}}
    capturer = names["capturer"]
    code, text = runtime.docker("exec", capturer, "tcpdump", "-y", "EN10MB", "-d", expression, check_exit=False)
    if code:
        raise CheckError("The extension-header filter did not compile: " + text.strip()[:500], classify_capture(code, text))
    ready = start_capture(capturer, base, interface, expression, CAPTURE_PACKETS)
    result["ready"] = [line for line in ready["stderr"].splitlines() if READY_LINE.fullmatch(line.strip())]
    result["exchanges"] = []
    for port in (CAPTURE_PORT, CAPTURE_EXCLUDED_PORT):
        code, text = runtime.docker("exec", generator, "python3", "-c", EXT_PROBE, target, str(port), str(CAPTURE_RESPONSE),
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
    code, text = runtime.docker("exec", capturer, "python3", "-c", STABLE_FILE, base + ".pcap", check_exit=False, timeout=30)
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
        code, text = runtime.docker("exec", names["capturer"], "python3", "-c", CAPTURE_EXCHANGE, "127.0.0.1",
                            str(CAPTURE_RESPONSE), "0", str(CAPTURE_PORT), check_exit=False)
        if code:
            raise CheckError("The loopback exchange failed: " + text.strip()[:300])
        record["seed"] = json.loads(text.strip().splitlines()[-1])
        time.sleep(0.5)
        before = runtime.docker("exec", names["capturer"], "python3", "-c", NAMESPACE)[1].strip()
        runtime.docker("kill", names["target"], timeout=CAPTURE_STOP_TIMEOUT)
        samples = []
        for _ in range(LOOPBACK_SAMPLES):
            time.sleep(LOOPBACK_INTERVAL)
            state = capture_state(names["capturer"], base, time.monotonic() + CAPTURE_STOP_TIMEOUT, "state read")
            sample = {"status": state["status"]}
            if state["status"] is None:
                sample.update(json.loads(runtime.docker("exec", names["capturer"], "python3", "-c", LOOPBACK_STATE,
                                                str(ready["pid"]))[1]))
                sample["namespace"] = runtime.docker("exec", names["capturer"], "python3", "-c", NAMESPACE)[1].strip()
                sample["interfaces"] = json.loads(runtime.docker("exec", names["capturer"], "python3", "-c",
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
    old = json.loads(runtime.docker("container", "inspect", names["target"])[1])[0]
    ready = start_capture(capturer, base, interface, expression, CAPTURE_PACKETS)
    result["ready"] = [line for line in ready["stderr"].splitlines() if READY_LINE.fullmatch(line.strip())]
    result["exchanges"] = exchange(names["peer"], target, (CAPTURE_PORT,), output, source=before)
    time.sleep(0.5)
    # sleep, the target's process, ignores SIGTERM; -t 0 restarts at once.
    runtime.docker("restart", "-t", "0", names["target"], timeout=60)
    new = json.loads(runtime.docker("container", "inspect", names["target"])[1])[0]
    if not new["State"]["Running"] or new["NetworkSettings"]["SandboxID"] == old["NetworkSettings"]["SandboxID"]:
        raise CheckError("The restarted target did not run in a new network sandbox")
    endpoint = new["NetworkSettings"]["Networks"][network]
    restart = {"before_port": before, "after_port": after, "new_address": endpoint["IPAddress"]}
    # tcpdump's state once the new generation runs, before its traffic.
    restart["status_after_restart"] = capture_state(capturer, base, time.monotonic() + CAPTURE_STOP_TIMEOUT,
                                                    "the capture's state was not read after the restart")["status"]
    start_server(names["renewed"], names["target"], helper, label)
    code, text = runtime.docker("exec", names["peer"], "python3", "-c", READY, restart["new_address"], str(CAPTURE_PORT),
                        check_exit=False)
    if code:
        raise CheckError("The server in the restarted target's namespace did not answer: " + text.strip())
    namespaces = {role: runtime.docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip()
                  for role in ("capturer", "renewed")}
    restart["followed"] = namespaces["capturer"] == namespaces["renewed"]
    result["exchanges"] += exchange(names["peer"], restart["new_address"], (CAPTURE_PORT,), output, source=after)
    time.sleep(0.5)
    state = wait_status(capturer, base, CAPTURE_STOP_TIMEOUT)
    restart["end"] = "exited" if state["status"] is not None else "kept running"
    # Neither the old interface nor the new generation's is in the helper's namespace.
    restart["interfaces"] = [found for address in sorted({mac.lower(), endpoint["MacAddress"].lower()})
                             for found in json.loads(runtime.docker("exec", capturer, "python3", "-c", CAPTURE_INTERFACE,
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
        code, text = runtime.docker("exec", names["capturer"], "tcpdump", *arguments, timeout=30, check_exit=False)
        controls[name] = {"expected": expected, "exit_code": code, "output": text.strip()[:500],
                          "kind": classify_capture(code, text) if code else None}
    # The capability is missing from the bounding set: the runtime refuses to
    # execute tcpdump, as in the quick check, but inside the target's namespace.
    runtime.docker("create", "--name", names["unprivileged"], "--label", label, "--pull=never",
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
    runtime.docker("run", "--detach", "--label", label, "--pull=never", "--platform", helper["platform"], "--name", name,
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
    runtime.docker("network", "create", "--internal", *(["--ipv6"] if dual_stack else []), "--label", label, network)
    runtime.docker("run", "--detach", "--label", label, "--pull=never", "--platform", target["platform"],
           "--name", names["target"], "--network", network, "--entrypoint=sleep", target["image_id"], "infinity")
    endpoint = json.loads(runtime.docker("container", "inspect", names["target"])[1])[0]["NetworkSettings"]["Networks"][network]
    start_server(names["server"], names["target"], helper, label)
    runtime.docker("run", *common, "--name", names["peer"], "--network", network, "--cap-drop=ALL",
           "--entrypoint=sleep", helper["image_id"], "infinity")
    # The image's own user, with NET_RAW alone and nothing else.
    runtime.docker("run", *common, "--name", names["capturer"], "--network", "container:" + names["target"], "--cap-drop=ALL",
           "--cap-add=NET_RAW", "--entrypoint=sleep", helper["image_id"], "infinity")
    uid, euid = json.loads(runtime.docker("exec", names["capturer"], "python3", "-c", CAPTURE_UID)[1])
    record["capturer"] = {"uid": uid, "euid": euid, "caps": ["NET_RAW"]}
    if 0 in (uid, euid):
        raise CheckError("The capturing helper runs as root", "image_unsupported")
    namespaces = {role: runtime.docker("exec", names[role], "python3", "-c", NAMESPACE)[1].strip()
                  for role in ("server", "capturer", "peer")}
    if namespaces["server"] != namespaces["capturer"] or namespaces["peer"] == namespaces["capturer"]:
        raise CheckError("The helpers are not in the expected namespaces: " + json.dumps(namespaces))
    found = json.loads(runtime.docker("exec", names["capturer"], "python3", "-c", CAPTURE_INTERFACE,
                              endpoint["MacAddress"])[1])
    if len(found) != 1:
        raise CheckError("Expected one interface with %s, found %s" % (endpoint["MacAddress"], json.dumps(found)))
    peer = json.loads(runtime.docker("container", "inspect", names["peer"])[1])[0]["NetworkSettings"]["Networks"][network]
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
            code, text = runtime.docker("exec", names["peer"], "python3", "-c", READY, addresses["target"][family], str(port),
                                check_exit=False)
            if code:
                raise CheckError("The server in the target's namespace did not answer: " + text.strip())
    return dict(addresses, interface=found[0]["name"], mac=endpoint["MacAddress"])


def compile_filter(capturer, peer):
    code, text = runtime.docker("exec", capturer, "tcpdump", "-y", "EN10MB", "-d", capture_filter(peer), check_exit=False)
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
                runtime.docker("run", "--detach", "--label", label, "--pull=never", "--platform", helper["platform"],
                       "--name", container, "--network", network, "--cap-drop=ALL", *options,
                       "--entrypoint=sleep", helper["image_id"], "infinity")
            code, text = runtime.docker("exec", container, "python3", "-c", EXT_PROBE, target, str(CAPTURE_PORT),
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
        result["cleanup"] = runtime.cleanup(label, output)
        if result["cleanup"]["status"] != "passed":
            result["status"] = "failed"
            result.setdefault("failure_kind", "checker_failure")
            result.setdefault("failure_stage", "cleanup")
        (output / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def quick(image, report, output):
    """After the probe passed: the refusal without NET_RAW, added to the
    quick checks. A refusal check that could not run raises; one that ran
    and was not refused fails the image."""
    refusal = capture_refusal(image, output)
    image["checks"].append(refusal)
    runtime.save(output, report)
    if refusal.get("failure_kind") == "checker_failure":
        raise CheckError("Could not run the refusal check: " + refusal.get("error", "cleanup failed"),
                         "checker_failure")
    if refusal["status"] != "passed":
        image["status"] = "failed"


def functional(args, image, report, output):
    """The capture scenario in a container of each target. Failures raise."""
    for reference in args.target:
        target = check.inspect_image(reference, args.platform)
        if target["platform"] != image["platform"]:
            raise CheckError("The target and the helper must use one platform: " + reference)
        print("Capturing in the namespace of a container of " + reference, flush=True)
        run = uuid.uuid4().hex[:12]
        report["targets"][reference] = capture_scenario(image, target, run, output / ("capture-" + run),
                                                        experiments=args.capture_experiments)
        runtime.save(output, report)
    failed = [reference for reference, result in report["targets"].items() if result["status"] != "passed"]
    if failed:
        kinds = {report["targets"][reference].get("failure_kind", "capture_failure") for reference in failed}
        raise CheckError("The capture scenario failed for: " + ", ".join(failed),
                         kinds.pop() if len(kinds) == 1 else "capture_failure")
