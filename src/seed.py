"""Create the database and fill it with synthetic data (no real people)."""
from db import DB_PATH, connect, create_schema

ACCOUNTS = [("A1", "Gold", "12 Lake View Road, Chennai"),
            ("A2", "Basic", "45 Hill Street, Pune")]
MEMBERS = [("M1", "A1", "Ravi"), ("M2", "A1", "Meena"),   # one shared family account
           ("M3", "A2", "Arjun")]                          # a separate customer
CARS = [
    ("C01", "Swift", "hatchback", "manual", "Chennai", 1500),
    ("C02", "i20", "hatchback", "automatic", "Chennai", 1800),
    ("C03", "City", "sedan", "manual", "Chennai", 2200),
    ("C04", "Verna", "sedan", "automatic", "Chennai", 2500),
    ("C05", "Creta", "SUV", "manual", "Chennai", 2800),
    ("C06", "XUV700", "SUV", "automatic", "Chennai", 3500),
    ("C07", "Seltos", "SUV", "automatic", "Chennai", 2400),
    ("C08", "Baleno", "hatchback", "manual", "Bengaluru", 1600),
    ("C09", "Ciaz", "sedan", "automatic", "Bengaluru", 2300),
    ("C10", "Nexon", "SUV", "manual", "Bengaluru", 2600),
    ("C11", "Harrier", "SUV", "automatic", "Bengaluru", 3600),
    ("C12", "Altroz", "hatchback", "automatic", "Pune", 1700),
    ("C13", "Slavia", "sedan", "manual", "Pune", 2100),
    ("C14", "Brezza", "SUV", "manual", "Pune", 2500),
    ("C15", "Scorpio", "SUV", "automatic", "Pune", 3300),
]
# (id, car, account, member, start, end, total, status, key, created)
RESERVATIONS = [
    ("R101", "C05", "A1", "M1", "2026-12-20", "2026-12-22", 5600, "booked", "seed-R101", "2026-11-30"),
    ("R102", "C02", "A1", "M2", "2026-12-24", "2026-12-26", 3600, "booked", "seed-R102", "2026-11-30"),
    ("R103", "C14", "A2", "M3", "2026-12-18", "2026-12-19", 2500, "booked", "seed-R103", "2026-11-30"),
    ("R104", "C01", "A1", "M1", "2026-11-10", "2026-11-12", 3000, "cancelled", "seed-R104", "2026-11-01"),
]


def seed(fresh: bool = True) -> None:
    conn = connect()
    if fresh:                                 # start clean for repeatable test runs. Drop the tables
        conn.execute("PRAGMA foreign_keys = OFF")   # instead of deleting the file: Windows refuses
        for (name,) in conn.execute(              # to delete a file another connection has open
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            conn.execute(f"DROP TABLE IF EXISTS {name}")
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
    create_schema(conn)
    conn.executemany("INSERT INTO accounts VALUES (?,?,?)", ACCOUNTS)
    conn.executemany("INSERT INTO members VALUES (?,?,?)", MEMBERS)
    conn.executemany("INSERT INTO cars VALUES (?,?,?,?,?,?)", CARS)
    conn.executemany("INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?)", RESERVATIONS)
    conn.commit()
    for table in ["accounts", "members", "cars", "reservations"]:
        n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"{table:13} {n} rows")
    conn.close()


if __name__ == "__main__":
    seed()