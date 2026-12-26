import sqlite3
import tempfile
import unittest
from pathlib import Path
from assistant import create_demo, template, query

class SQLTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Path(self.tmp.name)/"sample.db"
        create_demo(self.db)
    def tearDown(self):
        self.tmp.cleanup()
    def test_revenue(self):
        self.assertEqual(query(self.db,template("revenue by country"))["rows"][0],("Canada",45))
    def test_write_blocked(self):
        for sql in ("DELETE FROM Invoice","WITH c AS (SELECT 1) DELETE FROM Invoice","SELECT load_extension('x')","SELECT 1; DROP TABLE Track"):
            with self.subTest(sql=sql),self.assertRaises((ValueError,sqlite3.Error)):
                query(self.db,sql)
        self.assertEqual(query(self.db,"SELECT COUNT(*) FROM Invoice")["rows"],[(3,)])
    def test_truncation(self):
        self.assertTrue(query(self.db,"SELECT * FROM Invoice",1)["truncated"])

if __name__=="__main__":
    unittest.main()
