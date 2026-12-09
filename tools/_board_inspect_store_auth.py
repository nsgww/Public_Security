import sqlite3

conn = sqlite3.connect("file:/app/lg-store/database/lgstore.db?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
columns = [row["name"] for row in conn.execute("PRAGMA table_info(users)")]
print("users columns:", columns)
for row in conn.execute("SELECT * FROM users LIMIT 20"):
    data = dict(row)
    for secret in ("password", "password_hash", "token", "secret"):
        if secret in data:
            data[secret] = "<redacted>"
    print(data)
conn.close()
