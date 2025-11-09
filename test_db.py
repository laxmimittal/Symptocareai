# test_db.py
from config import SQLALCHEMY_DATABASE_URI
from sqlalchemy import create_engine, text

print("URI ->", SQLALCHEMY_DATABASE_URI)
try:
    engine = create_engine(SQLALCHEMY_DATABASE_URI, pool_pre_ping=True)
    with engine.connect() as conn:
        r = conn.execute(text("SELECT DATABASE();")).fetchone()
        print("Connected. Current database:", r[0])
        tables = conn.execute(text("SHOW TABLES;")).fetchall()
        print("Tables:", tables)
except Exception as e:
    print("Connection failed:", repr(e))
