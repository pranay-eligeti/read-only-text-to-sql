"""Read-only text-to-SQL with local model option and transparent offline templates."""
import argparse
import json
import sqlite3
import tempfile
import urllib.request
from contextlib import closing
from pathlib import Path

SCHEMA="""Customer(CustomerId, FirstName, Country)
Invoice(InvoiceId, CustomerId, InvoiceDate, Total)
Track(TrackId, Name, Genre, Milliseconds)"""


def create_demo(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("""
CREATE TABLE Customer(CustomerId INTEGER PRIMARY KEY,FirstName TEXT,Country TEXT);
CREATE TABLE Invoice(InvoiceId INTEGER PRIMARY KEY,CustomerId INTEGER,InvoiceDate TEXT,Total REAL);
CREATE TABLE Track(TrackId INTEGER PRIMARY KEY,Name TEXT,Genre TEXT,Milliseconds INTEGER);
INSERT INTO Customer VALUES(1,'Ava','Canada'),(2,'Noah','USA'),(3,'Mia','Canada');
INSERT INTO Invoice VALUES(1,1,'2025-01-10',25.00),(2,2,'2025-01-11',12.50),(3,3,'2025-02-01',20.00);
INSERT INTO Track VALUES(1,'North','Jazz',210000),(2,'South','Rock',180000),(3,'West','Jazz',240000);
""")


def template(question):
    q=question.lower()
    if "revenue" in q and "country" in q:
        return "SELECT c.Country, SUM(i.Total) AS Revenue FROM Invoice i JOIN Customer c ON c.CustomerId=i.CustomerId GROUP BY c.Country ORDER BY Revenue DESC"
    if "count" in q and "customer" in q:
        return "SELECT COUNT(*) AS Customers FROM Customer"
    if "average" in q and "track" in q:
        return "SELECT Genre, AVG(Milliseconds)/1000.0 AS AvgSeconds FROM Track GROUP BY Genre"
    raise ValueError("No offline template for this question; use local LLM mode")


def schema_from_db(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        return "\n".join(r[0] for r in conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"))


def model_sql(question, path, endpoint, model):
    prompt="Return one SQLite SELECT query only, with no markdown or explanation. Use only this schema:\n"+schema_from_db(path)
    body={"model":model,"messages":[{"role":"system","content":prompt},{"role":"user","content":question}],
          "temperature":0,"max_tokens":256}
    req=urllib.request.Request(endpoint,json.dumps(body).encode(),{"Content-Type":"application/json"})
    with urllib.request.urlopen(req,timeout=60) as res:
        return json.load(res)["choices"][0]["message"]["content"].strip()


ALLOWED_FUNCTIONS={"count","sum","avg","min","max","round","coalesce","ifnull","lower","upper",
                   "length","substr","strftime","date","datetime","abs","total","group_concat","like"}


def query(path, sql, limit=100):
    if not isinstance(sql,str) or not sql.strip().upper().startswith(("SELECT ","WITH ","SELECT\n","WITH\n")):
        raise ValueError("Only SELECT queries accepted")
    if len(sql)>10000 or not 1<=limit<=1000:
        raise ValueError("Query or limit out of bounds")
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.enable_load_extension(False)
        budget=0
        def progress():
            nonlocal budget
            budget+=1
            return int(budget>1000)
        def authorize(action,arg1,arg2,db,trigger):
            if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ):
                return sqlite3.SQLITE_OK
            if action==sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ALLOWED_FUNCTIONS:
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY
        conn.set_progress_handler(progress,1000)
        conn.set_authorizer(authorize)
        cur=conn.execute(sql)
        rows=cur.fetchmany(limit+1)
        return {"columns":[c[0] for c in cur.description],"rows":rows[:limit],"truncated":len(rows)>limit}


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("question")
    p.add_argument("--db")
    p.add_argument("--model")
    p.add_argument("--endpoint",default="http://127.0.0.1:11434/v1/chat/completions")
    args=p.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        path=args.db or str(Path(directory)/"synthetic.db")
        if not args.db:
            create_demo(path)
        sql=model_sql(args.question,path,args.endpoint,args.model) if args.model else template(args.question)
        print(json.dumps({"mode":"local-model" if args.model else "offline-template",
                          "database":"user supplied" if args.db else "synthetic Chinook-style",
                          "sql":sql,**query(path,sql)},indent=2))
