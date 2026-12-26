"""Round trips and benign damage for the native console transport, using only synthetic files."""

import base64
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight import capture, cli


NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


@contextmanager
def in_memory_directories():
    directories, files = set(), {}

    def mkdir(path, **kwargs):
        if path in directories:
            raise FileExistsError(str(path))
        directories.add(path)

    @contextmanager
    def create(path, mode):
        assert mode == "xb" and path.parent in directories
        if path in files:
            raise FileExistsError(str(path))
        buf = io.BytesIO()
        yield buf
        files[path] = buf.getvalue()

    def iter_dir(path):
        assert path in directories
        return iter([p for p in files if p.parent == path])

    def read(path):
        return files[path]

    with patch.object(Path, "mkdir", mkdir), patch.object(Path, "iterdir", iter_dir), \
         patch.object(Path, "read_bytes", read), patch.object(capture, "open", create, create=True):
        yield directories, files


def write_fixture(directory, label="witness result A"):
    digest, _ = capture.write_bundle(
        directory, {"device-inventory": {"label": label}}, {"image": capture.not_run("fixture")},
        {"kind": "fixture"}, NOW)
    return digest, capture.paste_lines(directory)


def text(lines):
    return "\n".join(lines) + "\n"


def payload(lines):
    return base64.b64decode("".join(line.split()[1] for line in lines[2:-1]))


def reframe(lines, data):
    """Reapply the paste framing after a benign byte change to a synthetic fixture."""
    data64 = base64.b64encode(data).decode("ascii")
    chunks = [data64[i:i + capture.CHUNK] for i in range(0, len(data64), capture.CHUNK)]
    return [f"{capture.PASTE_HEADER} lines={len(chunks)} bytes={len(data)}", lines[1],
            *(f"{n:04d} {chunk} {hashlib.sha256(chunk.encode()).hexdigest()[:8]}"
              for n, chunk in enumerate(chunks, 1)), capture.PASTE_END]


@contextmanager
def deny_io():
    with ExitStack() as stack:
        for target in ("builtins.open", "pathlib.Path.open", "pathlib.Path.read_bytes", "pathlib.Path.mkdir",
                       "pathlib.Path.iterdir", "os.open", "socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            stack.enter_context(patch(target, side_effect=AssertionError(target)))
        yield


class CapturePasteValidation(unittest.TestCase):
    def test_writer_rejects_result_filenames_restore_cannot_reconstruct(self):
        cases = (
            {"manifest": {}}, {"MANIFEST": {}},
            {"result": {}, "RESULT": {}}, {"CON": {}}, {"lpt1.foo": {}},
            {"x" * 60: {}}, {"bad\n": {}}, {"good": {}, "z bad": {}},
            {123: {}},
        )
        for results in cases:
            with self.subTest(names=list(results)), in_memory_directories() as (directories, files):
                steps = {"image": capture.not_run("fixture")}
                original_steps = dict(steps)
                with self.assertRaises(ValueError):
                    capture.write_bundle(Path("output"), results, steps, {"kind": "fixture"}, NOW)
                self.assertEqual(directories, set())
                self.assertEqual(files, {})
                self.assertEqual(steps, original_steps)

    def test_writer_accepts_portable_maximum_length_and_distinct_result_names(self):
        with in_memory_directories() as (_, all_files):
            source = Path("source")
            results = {"x" * 59: {"label": "long"}, "result-1": {"label": "normal"},
                       "Result-2": {"label": "case retained"}}
            steps = {}
            digest, _ = capture.write_bundle(source, results, steps, {"kind": "fixture"}, NOW)
            self.assertEqual(set(steps), set(results))
            files = {p.name: b for p, b in all_files.items() if p.parent == source}
            self.assertEqual(capture.decode_paste(text(capture.paste_lines(source))), (digest, files))

    def test_writer_roundtrip_decodes_without_io_and_ignores_surrounding_console(self):
        with in_memory_directories() as (_, all_files):
            inputs = []
            for n in range(3):
                source = Path(f"source-{n}")
                digest, lines = write_fixture(source, "result" + "x" * n)
                files = {p.name: b for p, b in all_files.items() if p.parent == source}
                inputs.append((digest, lines, files))
        self.assertEqual({len(payload(lines)) % 3 for _, lines, _ in inputs}, {0, 1, 2})
        with deny_io():
            for digest, lines, files in inputs:
                transcript = "console start\r\n" + "\r\n".join(lines[:3] + [""] + lines[3:]) + "\r\nprompt $"
                self.assertEqual(capture.decode_paste(transcript), (digest, files))

    def test_validate_file_checks_one_complete_native_paste_offline(self):
        with in_memory_directories():
            _, lines = write_fixture(Path("source"))
        good = text(lines)
        damaged = payload(lines).replace(b"witness result A", b"witness result B")
        self.assertNotEqual(damaged, payload(lines))
        cases = (
            (good, [], 0, "1", None),
            ("\r\n" + good.replace("\n", "\r\n"), [], 0, "1", None),
            (text(reframe(lines, damaged)), [], 1, "1", "invalid_evidence"),
            (text(lines[:-1]), [], 1, "1", "invalid_evidence"),
            (good + good, [], 1, "1", "invalid_evidence"),
            (good + "prompt $", [], 1, "1", "invalid_evidence"),
            (good.replace("paste/1", "paste/10", 1), [], 1, None, "unsupported_version"),
            (good, ["--reference-sha256", "unused"], 1, "1", "unexpected_reference_pin"),
        )
        for transcript, options, exit_code, version, reason in cases:
            with self.subTest(reason=reason, suffix=transcript[-10:]), deny_io():
                with patch.object(cli.safe, "read_small_file", return_value=transcript.encode()):
                    out, err = io.StringIO(), io.StringIO()
                    code = cli.main(["validate", "saved.txt", "--json", *options], out=out, err=err)
                self.assertEqual((code, err.getvalue()), (exit_code, ""))
                self.assertEqual(json.loads(out.getvalue()), {
                    "valid": reason is None, "kind": "capture-paste", "version": version, "code": reason,
                })

    def test_restore_reuses_decoder_and_retains_read_back_and_no_overwrite(self):
        with in_memory_directories() as (directories, files):
            source, restored = Path("source"), Path("restored")
            digest, lines = write_fixture(source)
            with patch.object(capture, "decode_paste", wraps=capture.decode_paste) as decoder, \
                 patch.object(capture, "bundle_hash", wraps=capture.bundle_hash) as read_back:
                self.assertEqual(capture.restore(text(lines), restored), digest)
            decoder.assert_called_once_with(text(lines))
            read_back.assert_called_once_with(restored)
            self.assertEqual({p.name: b for p, b in files.items() if p.parent == source},
                             {p.name: b for p, b in files.items() if p.parent == restored})
            with self.assertRaises(FileExistsError):
                capture.restore(text(lines), restored)
            code, out, err = self.restore_cli(text(lines), restored)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("already exists", err)
            self.assertEqual(directories, {source, restored})

    def test_benign_transport_damage_is_refused(self):
        with in_memory_directories():
            _, lines = write_fixture(Path("source"))
        line = lines[2]
        number, chunk, checksum = line.split()
        changed = [*lines]
        changed[2] = f"{number} {'A' if chunk[0] != 'A' else 'B'}{chunk[1:]} {checksum}"
        bad_count = [*lines]
        size = len(payload(lines))
        bad_count[0] = bad_count[0].replace(f"bytes={size}", f"bytes={size + capture.CHUNK * 2}")
        for bad, why in (
            (lines[:-1], "no end line found"),
            (changed, "checksum does not agree"),
            (bad_count, "header's line and byte counts do not agree"),
        ):
            with self.subTest(why=why), deny_io(), self.assertRaisesRegex(capture.Damaged, why):
                capture.decode_paste(text(bad))

    def test_truncated_member_and_stale_member_checksum_refuse_before_restore_writes(self):
        with in_memory_directories():
            _, lines = write_fixture(Path("source"))
        data = payload(lines)
        self.assertIn(b"witness result A", data)
        for changed, why in (
            (data[:-1], "member ends before its declared byte count"),
            (data.replace(b"witness result A", b"witness result B"), "does not agree with its own SHA256SUMS"),
        ):
            damaged = text(reframe(lines, changed))
            with self.subTest(why=why), deny_io(), self.assertRaisesRegex(capture.Damaged, why):
                capture.decode_paste(damaged)
            # Exercise the public restore wrapper as well, with no path access or creation permitted.
            with patch.object(cli.safe, "read_small_file", return_value=damaged.encode()), deny_io():
                out, err = io.StringIO(), io.StringIO()
                code = cli.main(["capture", "--restore", "console.txt", "-d", "uncreated"], out=out, err=err)
            self.assertEqual((code, out.getvalue()), (1, ""))
            self.assertIn("nothing was written", err.getvalue())
            self.assertIn(why, err.getvalue())

    def test_header_digest_is_not_a_substitute_for_member_checksum_checks(self):
        with in_memory_directories():
            _, lines = write_fixture(Path("source"))
        damaged = [*lines]
        damaged[1] = "sha256 " + "0" * 64
        with deny_io(), self.assertRaisesRegex(capture.Damaged, "hash does not agree with the header"):
            capture.decode_paste(text(damaged))

    def test_late_readback_refusal_tells_the_truth_and_keeps_output(self):
        witness = "private-readback-detail"
        for options in ({"return_value": "sha256:" + "0" * 64},
                        {"side_effect": OSError(witness)}, {"side_effect": ValueError(witness)}):
            with self.subTest(options=options), in_memory_directories() as (directories, files):
                source, dest = Path("source"), Path("output")
                _, lines = write_fixture(source)
                with patch.object(capture, "bundle_hash", **options) as read_back:
                    code, out, err = self.restore_cli(text(lines), dest)
                read_back.assert_called_once_with(dest)
                self.assert_late_refusal(code, out, err)
                self.assertNotIn(witness, err)
                self.assertIn(dest, directories)
                self.assertEqual({p.name: b for p, b in files.items() if p.parent == source},
                                 {p.name: b for p, b in files.items() if p.parent == dest})

    def test_late_write_failure_can_leave_partial_files(self):
        with in_memory_directories() as (directories, files):
            source, dest = Path("source"), Path("output")
            _, lines = write_fixture(source)
            create = capture.open

            def fail_after_first_file(path, mode):
                if path.name == "device-inventory.json":
                    raise OSError("private-output-detail")
                return create(path, mode)

            with patch.object(capture, "open", fail_after_first_file), \
                 patch.object(capture, "bundle_hash") as read_back:
                code, out, err = self.restore_cli(text(lines), dest)
            read_back.assert_not_called()
            self.assert_late_refusal(code, out, err)
            self.assertNotIn("private-output-detail", err)
            self.assertIn(dest, directories)
            self.assertEqual({p.name: b for p, b in files.items() if p.parent == dest},
                             {capture.SUMS: files[source / capture.SUMS]})

    def restore_cli(self, paste, dest):
        with patch.object(cli.safe, "read_small_file", return_value=paste.encode()):
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(["capture", "--restore", "console.txt", "-d", str(dest)], out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def assert_late_refusal(self, code, out, err):
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "Restore failed: output may remain and is not verified.\n")
        self.assertNotIn("nothing was written", err)

    def test_text_and_member_count_bounds_refuse_without_writes(self):
        with in_memory_directories():
            _, lines = write_fixture(Path("source"))
        good = text(lines)
        with deny_io(), patch.object(capture, "MAX_PASTE_TEXT_CHARS", len(good) - 1):
            with self.assertRaisesRegex(capture.Damaged, "not bounded text"):
                capture.decode_paste(good)
        with deny_io(), patch.object(capture, "MAX_PASTE_MEMBERS", 1):
            with self.assertRaisesRegex(capture.Damaged, "more files than restore accepts"):
                capture.decode_paste(good)
