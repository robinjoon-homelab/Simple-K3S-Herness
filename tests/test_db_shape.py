import hashlib
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infrastructure/monitoring"))
from db_shape import summarize


class ShapeTest(unittest.TestCase):
    def test_only_the_masked_structure_controls_grouping(self):
        expected = "SELECT ? . ? FROM ? ? WHERE ? . ? = ?"
        digest = hashlib.sha256(expected.encode()).hexdigest()[:16]
        for value in ("'private''JOIN'", "100200", "$17", ":private", "?"):
            result = summarize(f'select a.b from "private" a where a.c = {value}', "SELECT")
            self.assertEqual(result, (expected, digest))
        other = summarize("SELECT x.y FROM z x WHERE x.t IS NOT NULL", "SELECT")
        self.assertTrue(other[0])
        self.assertNotEqual(other[1], digest)

    def test_supported_shapes(self):
        cases = {
            "SELECT": "a.b,a.c FROM x a LEFT JOIN y b ON a.c=b.c WHERE a.d IN (?,?) ORDER BY a.c DESC LIMIT ?",
            "INSERT": "INTO x (a,b) VALUES (?,?) RETURNING a",
            "UPDATE": "x SET a=?,b=? WHERE c=?",
            "DELETE": "FROM x WHERE a=? AND b=?",
        }
        for op, fragment in cases.items():
            shape, fingerprint = summarize(op + " " + fragment, op)
            self.assertTrue(shape.startswith(op))
            self.assertNotRegex(shape, "[a-z0-9]")
            self.assertRegex(fingerprint, "^[a-f0-9]{16}$")

    def test_unrecognized_queries_have_no_shape_or_fingerprint(self):
        for value in (None, 42, "", "SELECT 'broken", "SELECT $$private$$", "SELECT 1; SELECT 2",
                      "SELECT 1 -- private", "SELECT /* private */ 1", "SELECT 'a\\'b'",
                      "SELECT 1 FROM x WHERE", "SELECT " + "a," * 200 + "a", "SELECT " + "x" * 8192,
                      "DELETE FROM x", "SELECT (SELECT 1)", "unparsed"):
            self.assertEqual(summarize(value, "SELECT"), ("", ""))
        self.assertEqual(summarize("SELECT 1", "DB"), ("", ""))
