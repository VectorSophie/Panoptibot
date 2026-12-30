"""dev/privacy_check.py against synthetic private lists. Every name, phrase and figure here is made up.
Strings that the generic rules flag are split so that this file passes the check itself."""
import importlib.util
import random
import tempfile
import unittest
from array import array
from pathlib import Path

spec = importlib.util.spec_from_file_location("privacy_check", Path(__file__).resolve().parents[1] / "dev" / "privacy_check.py")
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)


def lists(terms=(), phrases=(), figures=(), allow=()):
    d = Path(tempfile.mkdtemp())
    (d / "terms.tsv").write_text("".join(f"{k}\t{t}\n" for k, t in terms))
    (d / "phrases.u64").write_bytes(array("Q", sorted(PC.phrase_hash(PC.tokens(p)) for p in phrases)).tobytes())
    (d / "figures.txt").write_text("\n".join(map(str, figures)))
    (d / "allow.tsv").write_text("".join(f"{k}\t{v}\tsynthetic reason\n" for k, v in allow))
    return PC.Lists(d)


def realistic_id():
    """An id shaped like a real one, made at run time so this file never holds one."""
    rng = random.Random(7)
    return "1" + "".join(rng.choice("0123456789") for _ in range(17))


class GenericRules(unittest.TestCase):
    empty = PC.Lists(None)

    def cats(self, line):
        return [c.split("#")[0] for c in PC.check_line(line, self.empty)]

    def test_ids(self):
        self.assertIn("discord-id", self.cats(f"user {realistic_id()} said"))
        for synthetic in ("111111111111111111", "123456789012345678", "100000000000000000"):
            self.assertEqual(self.cats(f"id {synthetic}"), [])
        self.assertIn("discord-link", self.cats(f"https://discord.com/channels/{realistic_id()}/5/6"))
        self.assertEqual(self.cats("https://discord.com/channels/1/2/3"), [])

    def test_hosts_paths_addresses(self):
        self.assertIn("home-path", self.cats("cd /ho" "me/somebody/project"))
        self.assertEqual(self.cats("cd /home/<user>/project"), [])
        self.assertIn("ip-address", self.cats("ssh 10.1" ".2.3"))
        self.assertEqual(self.cats("http://127.0.0.1:8013 and 192.0.2.4"), [])
        self.assertIn("tailscale-name", self.cats("box.tail1234" ".ts.net"))
        self.assertIn("email", self.cats("mail someone" "@realmail.net"))
        self.assertEqual(self.cats("noreply@anthropic.com, a@example.com"), [])

    def test_secrets(self):
        self.assertIn("discord-webhook", self.cats("https://discord.com/api/" "webhooks/x/y"))
        self.assertIn("private-key", self.cats("-----BEGIN OPENSSH " "PRIVATE KEY-----"))
        self.assertIn("secret", self.cats("PASS" "WORD=Zq8vN2kLm4" "Rt7Yw1Xc"))
        self.assertEqual(self.cats("PASSWORD=<password>"), [])

    def test_private_files(self):
        found = PC.path_findings([".env", "deploy/.env.prod", ".env.example", "scope.local.toml", "x.py"])
        self.assertEqual([w for w, _ in found], [".env:0", "deploy/.env.prod:0", "scope.local.toml:0"])


class PrivateLists(unittest.TestCase):
    def test_terms_phrases_figures(self):
        L = lists(terms=[("member-name", "Zorblax"), ("server-term", "flimbo nights")],
                  phrases=["the glorbish incident at dawn"], figures=[4173])
        cats = lambda s: [c.split("#")[0] for c in PC.check_line(s, L)]
        self.assertEqual(cats("ask zorblax"), ["member-name"])
        self.assertEqual(cats("about Flimbo   nights again"), ["server-term"])
        self.assertEqual(cats("recall: The Glorbish Incident at dawn, fixed"), ["private-phrase"])
        self.assertEqual(cats("a return after 4173 days"), ["member-figure"])
        self.assertEqual(cats("4173 milliseconds; 4174 days; glorbish alone"), [])

    def test_allow_by_id_and_line(self):
        L = lists(terms=[("server-term", "roadmapz")])
        fid = PC.check_line("the roadmapz doc", L)[0].split("#")[1]
        line = "see the roadmapz"
        L2 = lists(terms=[("server-term", "roadmapz")], allow=[("id", fid)])
        self.assertEqual(PC.check_line("the roadmapz doc", L2), [])
        L3 = lists(terms=[("server-term", "roadmapz"), ("server-term", "other")], allow=[("line", PC.line_hash(line))])
        self.assertEqual(PC.check_line(line, L3), [])
        self.assertTrue(PC.check_line("other roadmapz", L3))

    def test_masked_hides_matches(self):
        L = lists(terms=[("member-name", "Zorblax")], phrases=["the glorbish incident at dawn"])
        spans = []
        line = "Zorblax wrote about the glorbish incident at dawn in May"
        PC.check_line(line, L, spans)
        out = PC.masked(line, spans)
        for w in ("Zorblax", "glorbish", "dawn"):
            self.assertNotIn(w, out)
        self.assertIn("wrote about", out)
        self.assertIn("in May", out)

    def test_scan_skips_lockfiles_and_flags_binaries(self):
        L = PC.Lists(None)
        items = [("uv.lock:3", "10.3" ".9.90"), ("a.png:0", None), ("data.bin:0", None), ("x.md:1", "ok")]
        self.assertEqual([w for w, _ in PC.scan(items, L)], ["data.bin:0"])

    def test_added_lines_numbers(self):
        diff = "+++ b/a.md\n@@ -1,0 +5,2 @@\n+one\n+two\n"
        self.assertEqual(list(PC.added_lines(diff)), [("a.md:5", "one"), ("a.md:6", "two")])


if __name__ == "__main__":
    unittest.main()
