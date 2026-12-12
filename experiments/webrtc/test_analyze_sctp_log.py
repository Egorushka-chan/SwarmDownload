"""Independent wire fixtures for the pre-Chromium diagnostic checks (§18.3)."""

from pathlib import Path
import tempfile
import unittest

from analyze_sctp_log import decode_sctp, parse_log, summarize

# Literal wire bytes, independent of the parser's constants, offsets and widths.
HEADER = "13 88 13 88 ca fe ba be 00 00 00 00 "
DATA = "00 03 00 14 00 00 00 0d 00 02 00 07 00 00 00 33 de ad be ef"
# RFC 9260 §3.3.4, cumulative 12, receiver credit 4660, received 14..15 and 17.
SACK = "03 00 00 18 00 00 00 0c 00 00 12 34 00 02 00 00 00 02 00 03 00 05 00 05"
SACK_DUPS = ("03 00 00 20 00 00 00 0c 00 00 12 34 00 02 00 02 "
             "00 02 00 03 00 05 00 05 00 00 00 0e fe dc ba 98")
# RFC 8260 §2.1 / pin idata_chunk.cc. Three bytes + pad, then one byte + pad.
BEGIN = "40 02 00 17 00 00 00 0e 00 02 00 00 12 34 56 78 00 00 00 35 aa bb cc 00"
END = "40 01 00 15 00 00 00 0f 00 02 00 00 12 34 56 78 00 00 00 01 dd 00 00 00"


class WireTests(unittest.TestCase):
    def test_rfc9260_example(self):
        sack, = decode_sctp(bytes.fromhex(HEADER + SACK))
        self.assertEqual((sack["cum_tsn"], sack["a_rwnd"]), (12, 4660))
        self.assertEqual(sack["gap_blocks"], [(2, 3), (5, 5)])
        self.assertEqual(sack["dup_tsns"], [])

    def test_data_and_sack_with_duplicates(self):
        data, sack = decode_sctp(bytes.fromhex(HEADER + DATA + " " + SACK_DUPS))
        self.assertEqual((data["tsn"], data["stream"], data["ssn"], data["ppid"], data["bytes"]),
                         (13, 2, 7, 51, 4))
        self.assertEqual(sack["gap_blocks"], [(2, 3), (5, 5)])
        self.assertEqual(sack["dup_tsns"], [14, 0xfedcba98])

    def test_interleaving_and_padding(self):
        first, last = decode_sctp(bytes.fromhex(HEADER + BEGIN + " " + END))
        self.assertEqual((first["tsn"], first["stream"], first["mid"], first["ppid"], first["bytes"]),
                         (14, 2, 0x12345678, 53, 3))
        self.assertNotIn("ssn", first)
        self.assertNotIn("fsn", first)
        self.assertEqual((last["tsn"], last["mid"], last["fsn"], last["bytes"]), (15, 0x12345678, 1, 1))
        self.assertNotIn("ppid", last)

    def test_init_ack_is_not_data(self):
        ack, = decode_sctp(bytes.fromhex(HEADER + "02 00 00 14 " + "01 " * 16))
        self.assertNotIn("tsn", ack)

    def test_no_partial_chunk_accounting(self):
        for bad in ("", "03 00 00 0c " + "00 " * 8, "03 00 00 00",
                    SACK_DUPS[:-12], SACK.replace("00 02 00 00", "00 03 00 00"),
                    "40 00 00 10 " + "00 " * 12, BEGIN[:-3], DATA + " ff"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                decode_sctp(bytes.fromhex(HEADER + bad))


A = "DcSctpTransport0-111-1"
B = "DcSctpTransport0-222-1"
FIRE = "timer name=t3-rtx count=1 baseMs=400"
CHANGE = "t3 oldCwnd=95280 newCwnd=1191 ssthresh=47640 oldOutstanding=80 outstandingBytes=40"
SAMPLE = "metrics cwnd=1191 ssthresh=47640 outstandingBytes=40 unackData=2 rwnd=65535 srttMs=0 rtxPackets=1"
ASSOC = "association localTag=9 peerTag=22"


def packet(name, t, n, chunk=DATA, direction="O"):
    wire = HEADER + chunk
    return (f"pw:browser [pid=12][err] {direction} 00:00:00.001 0000 {wire} # SCTP_PACKET {name}"
            f" t_ms={t} n={n} wire={len(bytes.fromhex(wire))}")


def diag(name, t, fields):
    return f"[19:27:1210/130000.000:VERBOSE1:x.cc:22] SCTP_DIAG {name}: t_ms={t} {fields}"


class TraceTests(unittest.TestCase):
    def report(self, *lines):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trace.txt"
            path.write_text("\n".join(lines), encoding="utf-8")
            return summarize(parse_log(path))

    def test_two_processes_same_transport_label_and_gap(self):
        # The shortened packet timestamp and launcher prefix deliberately give
        # no usable time. Fire, window change and retransmit share one clock tick.
        report = self.report(
            diag(A, 3599899, ASSOC), diag(B, 3599899, ASSOC),
            packet(A, 3599900, 1), packet(B, 3599900, 1),
            packet(A, 3599901, 2, SACK_DUPS, "I"), packet(B, 3599901, 2, SACK),
            diag(A, 3600315, FIRE), diag(A, 3600315, CHANGE), diag(A, 3600315, SAMPLE),
            packet(B, 3600315, 3, BEGIN), packet(A, 3600315, 3),
            diag(B, 3600315, FIRE))
        a, b = report["sockets"][A], report["sockets"][B]
        self.assertEqual((a["sacks_in"], a["sacks_out"], b["sacks_in"], b["sacks_out"]), (1, 0, 0, 1))
        self.assertEqual((a["gap_blocks_total"], a["dup_tsns_total"], a["a_rwnd_min"]), (2, 2, 4660))
        self.assertIsNone(b["a_rwnd_min"])
        self.assertEqual(report["cwnd_series"][0]["t_ms"], 3600315)
        self.assertEqual(report["cwnd_series"][0]["name"], A)
        aw, bw = a["windows"][0], b["windows"][0]
        self.assertEqual((aw["duration_ms"], bw["duration_ms"]), (415, 415))
        self.assertEqual([e["kind"] for e in aw["events"]], ["sack", "timer", "t3", "metrics"])
        self.assertEqual(bw["events_inside"], 0)
        self.assertEqual([a["retransmitted_data"], b["retransmitted_data"]], [1, 0])
        link, = a["t3_followups"]
        self.assertEqual(link["last_sack"]["cum_tsn"], 12)
        self.assertEqual(link["fire"]["t_ms"], 3600315)
        self.assertEqual(link["change"]["old_cwnd"], 95280)
        self.assertEqual(link["next_data"], aw["after"])
        self.assertEqual(aw["after"]["repeated"], [{"tsn": 13, "previous": {"t_ms": 3599900, "line": 3}}])
        self.assertIsNone(b["t3_followups"][0]["next_data"])

    def test_timer_alone_does_not_prove_retransmission(self):
        a = self.report(packet(A, 0, 1), diag(A, 400, FIRE), packet(A, 415, 2, BEGIN),
                        packet(A, 416, 3))["sockets"][A]
        self.assertEqual(a["windows"][0]["events_inside"], 1)
        self.assertEqual(a["t3_followups"][0]["next_data"]["repeated"], [])
        self.assertIsNone(a["t3_followups"][0]["change"])
        self.assertEqual(a["retransmitted_data"], 1)

    def test_new_tcb_restarts_tsn_history(self):
        report = self.report(diag(A, 0, ASSOC), packet(A, 1, 1), diag(A, 2, FIRE),
                             diag(A, 402, "association localTag=1 peerTag=2"), packet(A, 416, 2))
        self.assertEqual(set(report["sockets"]), {A, A + "#2"})
        for socket in report["sockets"].values():
            self.assertEqual((socket["retransmitted_data"], socket["windows"]), (0, []))

    def test_stock_packet_does_not_inherit_unscoped_timer(self):
        stock = f"O 13:00:00.100 0000 {HEADER + DATA} # SCTP_PACKET old"
        report = self.report(stock, "t3-rtx timer expired (count=1, duration=400 ms)",
                             stock.replace(".100", ".515"))
        old = report["sockets"]["old"]
        self.assertEqual(old["clock"], "legacy")
        self.assertEqual(old["windows"][0]["events_inside"], 0)

    def test_stock_chrome_renderer_ids(self):
        prefix = r"[111:99:1212/151457.025:VERBOSE1:webrtc\text_pcap_packet_observer.cc:23]"
        message = f"O 00:01:00.001 0000 {HEADER + DATA} # SCTP_PACKET DcSctpTransport0"
        report = self.report(prefix, "", message, prefix.replace("111", "222"), "", message)
        self.assertEqual(set(report["sockets"]), {"DcSctpTransport0@111", "DcSctpTransport0@222"})
        for socket in report["sockets"].values():
            self.assertEqual(socket["retransmitted_data"], 0)

    def test_repeated_idata_in_bundle_keeps_all_tsns(self):
        a = self.report(packet(A, 1, 1, BEGIN), diag(A, 401, FIRE), diag(A, 401, CHANGE),
                        packet(A, 401, 2, BEGIN + " " + END))["sockets"][A]
        self.assertEqual((a["data_sent"], a["data_bytes"]), (3, 7))
        after = a["windows"][0]["after"]
        self.assertEqual([c["tsn"] for c in after["chunks"]], [14, 15])
        self.assertEqual([r["tsn"] for r in after["repeated"]], [14])

    def test_broken_capture_does_not_create_spurious_gap(self):
        valid = packet(A, 100, 1)
        for bad in (packet(A, 99, 2), packet(A, 500, 3), packet(A, 101, 2)[:-1],
                    diag(A, 102, "send_failed"), diag(A, 102, "timer name=t3-rtx"),
                    valid.split(" t_ms")[0]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.report(valid, bad)
        with self.assertRaises(ValueError):
            self.report("no packet output")


if __name__ == "__main__":
    unittest.main()
