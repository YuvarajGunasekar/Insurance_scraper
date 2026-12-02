"""
db/verify_db.py
===============
One-command script to verify all normalized relational tables and foreign keys in PostgreSQL.

Usage:
    python -m db.verify_db
"""

from __future__ import annotations

from db.connection import get_connection, get_dict_cursor, get_pg_config, pg_sql


def verify() -> None:
    print("=" * 75)
    print("  INSURANCE SCRAPER — POSTGRESQL RELATIONAL SCHEMA VERIFICATION")
    print("=" * 75)

    cfg = get_pg_config()
    try:
        with get_connection(readonly=True) as conn:
            with get_dict_cursor(conn) as cur:
                print(
                    f"\n[OK] Connected to PostgreSQL: "
                    f"{cfg['user']}@{cfg['host']}:{cfg['port']}/{cfg['dbname']}\n"
                )

                tables = (
                    ("automation_config", "Portal & Automation Runtime Config"),
                    ("insurance_quote", "Master Quote Table"),
                    ("vehicle_details", "Vehicle Details Form Section"),
                    ("cover_details", "Cover Details Form Section (OD/TP/Addons)"),
                    ("customer_details", "Customer Details Form Section"),
                    ("nominee_details", "Nominee Details Form Section"),
                    ("address_details", "Communication & Permanent Address Section"),
                    ("premium_details", "Premium Summary Section"),
                )

                print("-" * 75)
                print(f" {'TABLE NAME':<22} | {'ROWS':<6} | {'FORM SECTION / ROLE':<40}")
                print("-" * 75)
                for tbl, desc in tables:
                    cur.execute(
                        pg_sql.SQL("SELECT count(*) AS cnt FROM {};").format(
                            pg_sql.Identifier(tbl)
                        )
                    )
                    cnt = cur.fetchone()["cnt"]
                    print(f" {tbl:<22} | {cnt:<6} | {desc:<40}")
                print("-" * 75)

                print("\n" + "=" * 75)
                print("  ACTIVE FOREIGN KEY CONSTRAINTS")
                print("=" * 75)
                cur.execute(
                    """
                    SELECT
                        tc.table_name, kcu.column_name,
                        ccu.table_name AS foreign_table_name,
                        ccu.column_name AS foreign_column_name
                    FROM
                        information_schema.table_constraints AS tc
                        JOIN information_schema.key_column_usage AS kcu
                          ON tc.constraint_name = kcu.constraint_name
                          AND tc.table_schema = kcu.table_schema
                        JOIN information_schema.constraint_column_usage AS ccu
                          ON ccu.constraint_name = tc.constraint_name
                          AND ccu.table_schema = tc.table_schema
                    WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema='public'
                    ORDER BY tc.table_name;
                    """
                )
                for fk in cur.fetchall():
                    print(
                        f"  [FK LINK] {fk['table_name']}.{fk['column_name']}"
                        f"  ──>  {fk['foreign_table_name']}.{fk['foreign_column_name']}"
                    )

                print("\n" + "=" * 75)
                print("  LATEST QUOTE DATA (VIEW: v_complete_insurance_quote)")
                print("=" * 75)
                cur.execute(
                    """
                    SELECT quote_id, registration_number, policy_start_date, vehicle_make_model,
                           cust_first_name, nominee_name, addr_city, idv, net_premium, total_premium
                    FROM v_complete_insurance_quote
                    ORDER BY quote_id DESC LIMIT 1;
                    """
                )
                latest = cur.fetchone()
                if latest:
                    for key, value in latest.items():
                        print(f"  {key:<22} : {value}")
                else:
                    print("  No quotes found yet.")

        print("\n" + "=" * 75)
        print("  ALL VERIFICATIONS COMPLETED SUCCESSFULLY!")
        print("=" * 75)
    except Exception as exc:
        print(f"\n[ERROR] PostgreSQL verification failed: {exc}")


if __name__ == "__main__":
    verify()
