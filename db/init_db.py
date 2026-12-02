"""
db/init_db.py  (Unified Clean Schema — Exactly 7 Relational Tables)
==================================================================
Eliminates all duplicate tables and maintains ONLY the 7 canonical relational
tables corresponding to the IndusInd form sections:

The 7 Relational Tables:
------------------------
  1. insurance_quote   - Master quote/session table (proposal #, trace id, dates, flow flags)
  2. vehicle_details   - Vehicle Details section (FK: quote_id -> insurance_quote.id)
  3. cover_details     - Cover Details section (FK: quote_id -> insurance_quote.id)
  4. customer_details  - Customer Details section (FK: quote_id -> insurance_quote.id)
  5. nominee_details   - Nominee Details section (FK: quote_id -> insurance_quote.id, customer_id -> customer_details.id)
  6. address_details   - Communication & Permanent Address (FK: quote_id -> insurance_quote.id)
  7. premium_details   - Scraped Premium Summary (FK: quote_id -> insurance_quote.id)

Master View:
------------
  v_complete_insurance_quote - Joins all 7 tables together
  v_scrape_input_flat        - Alias view for backwards compatibility

Usage:
    python -m db.init_db
"""

from __future__ import annotations

import logging
import sys

from db.connection import OperationalError, connect_direct, get_pg_config, pg_sql

# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("db.init")

# ---------------------------------------------------------------------------
# 0. Automation Portal & Runtime Configuration Table: automation_config
# ---------------------------------------------------------------------------
CREATE_AUTOMATION_CONFIG_SQL = """
CREATE TABLE IF NOT EXISTS automation_config (
    id                              SERIAL          PRIMARY KEY,
    profile_name                    TEXT            NOT NULL UNIQUE,
    website_url                     TEXT            NOT NULL,
    username                        TEXT            NOT NULL,
    password                        TEXT            NOT NULL,
    allowed_hosts                   TEXT,
    scraper_callable                TEXT,
    vehicle_details_url             TEXT,
    session_check_url               TEXT,
    login_path_marker               TEXT,
    username_selector               TEXT,
    password_selector               TEXT,
    login_button_selector           TEXT,
    success_selector                TEXT,
    failure_selector                TEXT,
    captcha_selector                TEXT,
    browser                         TEXT,
    headless                        BOOLEAN,
    timeout_ms                      INTEGER,
    navigation_timeout_ms           INTEGER,
    download_timeout_ms             INTEGER,
    max_attempts                    INTEGER,
    retry_backoff_seconds           DOUBLE PRECISION,
    max_captcha_attempts            INTEGER,
    allow_manual_captcha_fallback   BOOLEAN,
    login_max_attempts              INTEGER,
    captcha_wait_timeout_ms         INTEGER,
    login_keep_open_ms              INTEGER,
    keep_browser_open_seconds       INTEGER,
    poll_interval_ms                INTEGER,
    ui_settle_ms                    INTEGER,
    expected_login_success          BOOLEAN,
    debug_discover_inputs           BOOLEAN,
    debug_dump_proposal_fields      BOOLEAN,
    debug_save_captcha_image        BOOLEAN,
    portal_config                   JSONB           DEFAULT '{}',
    is_active                       BOOLEAN         NOT NULL DEFAULT TRUE,
    notes                           TEXT,
    created_at                      TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at                      TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_automation_config_active
    ON automation_config (is_active, updated_at DESC);
"""

# ---------------------------------------------------------------------------
# 1. Master Table: insurance_quote
# ---------------------------------------------------------------------------
CREATE_INSURANCE_QUOTE_SQL = """
CREATE TABLE IF NOT EXISTS insurance_quote (
    id                      SERIAL          PRIMARY KEY,
    automation_config_id    INTEGER         REFERENCES automation_config(id) ON DELETE SET NULL,
    registration_number     TEXT            NOT NULL,
    policy_start_date       TEXT,
    purchase_date           TEXT,
    business_type           TEXT,
    customer_type           TEXT,
    cover_type              TEXT,
    proposal_number         TEXT,
    trace_id                TEXT,
    -- Automation flow flags
    continue_to_buy         BOOLEAN         NOT NULL,
    validate_customer       BOOLEAN         NOT NULL,
    upload_document         BOOLEAN         NOT NULL,
    upload_doc_type         TEXT,
    upload_doc_path         TEXT,
    save_proposal           BOOLEAN         NOT NULL,
    proceed_to_payment      BOOLEAN         NOT NULL,
    click_get_coverage_details BOOLEAN NOT NULL,
    click_calculate_premium BOOLEAN NOT NULL,
    is_active               BOOLEAN         NOT NULL,
    notes                   TEXT,
    scraped_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (registration_number, policy_start_date)
);

CREATE INDEX IF NOT EXISTS idx_insurance_quote_scraped_at
    ON insurance_quote (scraped_at DESC);
"""

# ---------------------------------------------------------------------------
# 2. Vehicle Details Section Table: vehicle_details
# ---------------------------------------------------------------------------
CREATE_VEHICLE_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS vehicle_details (
    id                      SERIAL          PRIMARY KEY,
    quote_id                INTEGER         NOT NULL
                                            REFERENCES insurance_quote(id) ON DELETE CASCADE,
    registration_number     TEXT            NOT NULL,
    rto_location            TEXT,
    make_model_variant      TEXT,
    vehicle_make_model      TEXT,
    fuel_type               TEXT,
    manufacturing_year      TEXT,
    manufacturing_month     TEXT,
    idv                     TEXT,
    engine_number           TEXT,
    chassis_number          TEXT,
    seating_capacity        TEXT,
    cc_watt                 TEXT,
    vehicle_segment         TEXT,
    zone                    TEXT,
    lcc                     TEXT,
    ex_showroom_price       TEXT,
    is_new_vehicle          BOOLEAN,
    ncb_eligibility         TEXT,
    discount_percent        INTEGER,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_vehicle_details_quote
    ON vehicle_details (quote_id);
"""

# ---------------------------------------------------------------------------
# 3. Cover Details Section Table: cover_details
# ---------------------------------------------------------------------------
CREATE_COVER_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS cover_details (
    id                                  SERIAL  PRIMARY KEY,
    quote_id                            INTEGER NOT NULL
                                                REFERENCES insurance_quote(id) ON DELETE CASCADE,

    -- OD Package Covers
    basic_od                            BOOLEAN,
    non_electrical_accessories          BOOLEAN,
    electrical_accessories              BOOLEAN,
    geo_extension                       BOOLEAN,
    driving_tuition                     BOOLEAN,
    fibre_glass_tank                    BOOLEAN,
    voluntary_deductible                BOOLEAN,
    anti_theft_device                   BOOLEAN,
    specially_designed                  BOOLEAN,
    automobile_association              BOOLEAN,

    -- Liability Covers
    tppd                                BOOLEAN,
    tppd_limit                          TEXT,
    basic_liability                     BOOLEAN,
    pa_to_owner_driver                  BOOLEAN,
    cpa_tenure                          TEXT,
    pa_to_named_passenger               BOOLEAN,
    pa_to_unnamed_passenger             BOOLEAN,
    pa_to_paid_driver                   BOOLEAN,
    liability_to_paid_driver            BOOLEAN,
    liability_to_employees              BOOLEAN,

    -- AddOn Covers
    nil_depreciation                    BOOLEAN,
    nil_depreciation_first_time         BOOLEAN,
    electric_motor_protect              BOOLEAN,
    ev_battery_protection               BOOLEAN,
    ev_charger_cover                    BOOLEAN,
    hospi_cash_30                       BOOLEAN,
    hospi_cash_15                       BOOLEAN,
    emergency_medical                   BOOLEAN,
    assistance_cover_tw_shield          BOOLEAN,
    assistance_cover_tw                 BOOLEAN,
    assistance_cover_24x7               BOOLEAN,
    key_protect                         BOOLEAN,
    daily_allowance_7days               BOOLEAN,
    emi_protection                      BOOLEAN,
    helmet_cover                        BOOLEAN,
    is_side_car                         BOOLEAN,

    created_at                          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_cover_details_quote
    ON cover_details (quote_id);
"""

# ---------------------------------------------------------------------------
# 4. Customer Details Section Table: customer_details
# ---------------------------------------------------------------------------
CREATE_CUSTOMER_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS customer_details (
    id                  SERIAL          PRIMARY KEY,
    quote_id            INTEGER         NOT NULL
                                        REFERENCES insurance_quote(id) ON DELETE CASCADE,
    first_name          TEXT,
    middle_name         TEXT,
    last_name           TEXT,
    dob                 TEXT,
    pan                 TEXT,
    gender              TEXT,
    occupation          TEXT,
    marital_status      TEXT,
    mobile              TEXT,
    email               TEXT,
    aadhar              TEXT,
    nationality         TEXT,
    registered_gst      TEXT,
    related_party       TEXT,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_customer_details_quote
    ON customer_details (quote_id);
"""

# ---------------------------------------------------------------------------
# 5. Nominee Details Section Table: nominee_details
# ---------------------------------------------------------------------------
CREATE_NOMINEE_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS nominee_details (
    id                  SERIAL          PRIMARY KEY,
    quote_id            INTEGER         NOT NULL
                                        REFERENCES insurance_quote(id) ON DELETE CASCADE,
    customer_id         INTEGER         REFERENCES customer_details(id) ON DELETE CASCADE,
    nominee_name        TEXT,
    nominee_dob         TEXT,
    nominee_relation    TEXT,
    nominee_age         TEXT,
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_nominee_details_quote
    ON nominee_details (quote_id);
"""

# ---------------------------------------------------------------------------
# 6. Address Details Section Table: address_details
# ---------------------------------------------------------------------------
CREATE_ADDRESS_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS address_details (
    id                  SERIAL          PRIMARY KEY,
    quote_id            INTEGER         NOT NULL
                                        REFERENCES insurance_quote(id) ON DELETE CASCADE,

    -- Communication Address
    comm_flat           TEXT,
    comm_building       TEXT,
    comm_street         TEXT,
    comm_landmark       TEXT,
    comm_pincode        TEXT,
    comm_state          TEXT,
    comm_city           TEXT,
    comm_mobile         TEXT,
    comm_email          TEXT,

    -- Permanent Address
    perm_same_as_comm   BOOLEAN         NOT NULL,
    perm_flat           TEXT,
    perm_building       TEXT,
    perm_street         TEXT,
    perm_landmark       TEXT,
    perm_pincode        TEXT,
    perm_state          TEXT,
    perm_city           TEXT,

    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_address_details_quote
    ON address_details (quote_id);
"""

# ---------------------------------------------------------------------------
# 7. Premium Summary Section Table: premium_details
# ---------------------------------------------------------------------------
CREATE_PREMIUM_DETAILS_SQL = """
CREATE TABLE IF NOT EXISTS premium_details (
    id                  SERIAL          PRIMARY KEY,
    quote_id            INTEGER         NOT NULL
                                        REFERENCES insurance_quote(id) ON DELETE CASCADE,
    idv                 TEXT,
    base_od_premium     TEXT,
    tp_premium          TEXT,
    gst                 TEXT,
    net_premium         TEXT,
    total_premium       TEXT,
    extra_fields        JSONB           DEFAULT '{}',
    created_at          TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    UNIQUE (quote_id)
);

CREATE INDEX IF NOT EXISTS idx_premium_details_quote
    ON premium_details (quote_id);
"""

# ---------------------------------------------------------------------------
# Complete View: v_complete_insurance_quote
# ---------------------------------------------------------------------------
CREATE_COMPLETE_QUOTE_VIEW_SQL = """
CREATE OR REPLACE VIEW v_complete_insurance_quote AS
SELECT
    q.id                            AS quote_id,
    q.id                            AS id,
    q.automation_config_id,
    q.registration_number,
    q.policy_start_date,
    q.purchase_date,
    q.business_type,
    q.customer_type,
    q.cover_type,
    q.proposal_number,
    q.trace_id,
    q.continue_to_buy,
    q.validate_customer,
    q.upload_document,
    q.upload_doc_type,
    q.upload_doc_path,
    q.save_proposal,
    q.proceed_to_payment,
    q.click_get_coverage_details,
    q.click_calculate_premium,
    q.is_active,
    q.notes,
    q.scraped_at,
    q.created_at,
    q.updated_at,

    -- Vehicle section
    v.rto_location,
    v.make_model_variant,
    v.vehicle_make_model,
    v.fuel_type,
    v.manufacturing_year,
    v.manufacturing_month,
    v.idv                           AS idv,
    v.engine_number,
    v.chassis_number,
    v.seating_capacity,
    v.cc_watt,
    v.vehicle_segment,
    v.zone,
    v.lcc,
    v.ex_showroom_price,
    v.is_new_vehicle,
    v.ncb_eligibility,
    v.discount_percent,

    -- Cover section (OD)
    c.basic_od                      AS cover_basic_od,
    c.non_electrical_accessories    AS cover_non_electrical_accessories,
    c.electrical_accessories        AS cover_electrical_accessories,
    c.geo_extension                 AS cover_geo_extension,
    c.driving_tuition               AS cover_driving_tuition,
    c.fibre_glass_tank              AS cover_fibre_glass_tank,
    c.voluntary_deductible          AS cover_voluntary_deductible,
    c.anti_theft_device             AS cover_anti_theft_device,
    c.specially_designed            AS cover_specially_designed,
    c.automobile_association        AS cover_automobile_association,

    -- Cover section (Liability)
    c.tppd                          AS cover_tppd,
    c.tppd_limit                    AS cover_tppd_limit,
    c.basic_liability               AS cover_basic_liability,
    c.pa_to_owner_driver            AS cover_pa_to_owner_driver,
    c.cpa_tenure                    AS cover_cpa_tenure,
    c.pa_to_named_passenger         AS cover_pa_to_named_passenger,
    c.pa_to_unnamed_passenger       AS cover_pa_to_unnamed_passenger,
    c.pa_to_paid_driver             AS cover_pa_to_paid_driver,
    c.liability_to_paid_driver      AS cover_liability_to_paid_driver,
    c.liability_to_employees        AS cover_liability_to_employees,

    -- Cover section (Addon)
    c.nil_depreciation              AS cover_nil_depreciation,
    c.nil_depreciation_first_time   AS cover_nil_depreciation_first_time,
    c.electric_motor_protect        AS cover_electric_motor_protect,
    c.ev_battery_protection         AS cover_ev_battery_protection,
    c.ev_charger_cover              AS cover_ev_charger_cover,
    c.hospi_cash_30                 AS cover_hospi_cash_30,
    c.hospi_cash_15                 AS cover_hospi_cash_15,
    c.emergency_medical             AS cover_emergency_medical,
    c.assistance_cover_tw_shield    AS cover_assistance_cover_tw_shield,
    c.assistance_cover_tw           AS cover_assistance_cover_tw,
    c.assistance_cover_24x7         AS cover_assistance_cover_24x7,
    c.key_protect                   AS cover_key_protect,
    c.daily_allowance_7days         AS cover_daily_allowance_7days,
    c.emi_protection                AS cover_emi_protection,
    c.helmet_cover                  AS cover_helmet_cover,
    c.is_side_car                   AS cover_is_side_car,

    -- Scraped booleans (aliases)
    c.basic_od                      AS scraped_basic_od,
    c.non_electrical_accessories    AS scraped_non_electrical_accessories,
    c.electrical_accessories        AS scraped_electrical_accessories,
    c.geo_extension                 AS scraped_geo_extension,
    c.driving_tuition               AS scraped_driving_tuition,
    c.fibre_glass_tank              AS scraped_fibre_glass_tank,
    c.voluntary_deductible          AS scraped_voluntary_deductible,
    c.anti_theft_device             AS scraped_anti_theft_device,
    c.specially_designed            AS scraped_specially_designed,
    c.automobile_association        AS scraped_automobile_association,
    c.tppd                          AS scraped_tppd,
    c.tppd_limit                    AS scraped_tppd_limit,
    c.basic_liability               AS scraped_basic_liability,
    c.pa_to_owner_driver            AS scraped_pa_to_owner_driver,
    c.cpa_tenure                    AS scraped_cpa_tenure,
    c.pa_to_named_passenger         AS scraped_pa_to_named_passenger,
    c.pa_to_unnamed_passenger       AS scraped_pa_to_unnamed_passenger,
    c.pa_to_paid_driver             AS scraped_pa_to_paid_driver,
    c.liability_to_paid_driver      AS scraped_liability_to_paid_driver,
    c.liability_to_employees        AS scraped_liability_to_employees,
    c.nil_depreciation              AS scraped_nil_depreciation,
    c.electric_motor_protect        AS scraped_electric_motor_protect,
    c.ev_battery_protection         AS scraped_ev_battery_protection,
    c.ev_charger_cover              AS scraped_ev_charger_cover,
    c.hospi_cash_30                 AS scraped_hospi_cash_30,
    c.hospi_cash_15                 AS scraped_hospi_cash_15,
    c.emergency_medical             AS scraped_emergency_medical,
    c.assistance_cover_tw_shield    AS scraped_assistance_cover_tw_shield,
    c.assistance_cover_tw           AS scraped_assistance_cover_tw,
    c.assistance_cover_24x7         AS scraped_assistance_cover_24x7,
    c.key_protect                   AS scraped_key_protect,
    c.daily_allowance_7days         AS scraped_daily_allowance_7days,
    c.emi_protection                AS scraped_emi_protection,
    c.helmet_cover                  AS scraped_helmet_cover,
    c.is_side_car                   AS scraped_is_side_car,

    -- Customer section
    cust.id                         AS customer_id,
    cust.first_name                 AS cust_first_name,
    cust.middle_name                AS cust_middle_name,
    cust.last_name                  AS cust_last_name,
    cust.dob                        AS cust_dob,
    cust.pan                        AS cust_pan,
    cust.gender                     AS cust_gender,
    cust.occupation                 AS cust_occupation,
    cust.marital_status             AS cust_marital_status,
    cust.mobile                     AS cust_mobile,
    cust.email                      AS cust_email,
    cust.aadhar                     AS cust_aadhar,
    cust.nationality                AS cust_nationality,
    cust.registered_gst             AS cust_registered_gst,
    cust.related_party              AS cust_related_party,

    -- Nominee section
    nom.nominee_name,
    nom.nominee_dob,
    nom.nominee_relation,
    nom.nominee_age,

    -- Address section
    addr.comm_flat                  AS addr_flat,
    addr.comm_building              AS addr_building,
    addr.comm_street                AS addr_street,
    addr.comm_landmark              AS addr_landmark,
    addr.comm_pincode               AS addr_pincode,
    addr.comm_state                 AS addr_state,
    addr.comm_city                  AS addr_city,
    addr.comm_mobile                AS addr_mobile,
    addr.comm_email                 AS addr_email,
    addr.perm_same_as_comm          AS addr_perm_same_as_comm,
    addr.perm_flat,
    addr.perm_building,
    addr.perm_street,
    addr.perm_landmark,
    addr.perm_pincode,
    addr.perm_state,
    addr.perm_city,

    -- Premium section
    p.idv                           AS scraped_idv,
    p.base_od_premium,
    p.tp_premium,
    p.gst,
    p.net_premium,
    p.total_premium,
    p.extra_fields

FROM insurance_quote q
LEFT JOIN vehicle_details  v    ON v.quote_id    = q.id
LEFT JOIN cover_details    c    ON c.quote_id    = q.id
LEFT JOIN customer_details cust ON cust.quote_id = q.id
LEFT JOIN nominee_details  nom  ON nom.quote_id  = q.id
LEFT JOIN address_details  addr ON addr.quote_id = q.id
LEFT JOIN premium_details  p    ON p.quote_id    = q.id;
"""

# Backwards compatibility flat view
CREATE_FLAT_INPUT_VIEW_SQL = """
CREATE OR REPLACE VIEW v_scrape_input_flat AS
SELECT * FROM v_complete_insurance_quote;
"""


def create_database() -> None:
    cfg = get_pg_config()
    db_name = cfg["dbname"]
    log.info("Connecting to PostgreSQL server at %s:%s ...", cfg["host"], cfg["port"])
    conn = None
    cur = None
    try:
        conn = connect_direct("postgres")
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s;", (db_name,))
        if cur.fetchone():
            log.info("Database '%s' already exists — skipping creation.", db_name)
        else:
            cur.execute(pg_sql.SQL("CREATE DATABASE {}").format(pg_sql.Identifier(db_name)))
            log.info("Database '%s' created.", db_name)
    except OperationalError as exc:
        log.error("Cannot connect to PostgreSQL: %s", exc)
        raise RuntimeError(f"Cannot connect to PostgreSQL: {exc}") from exc
    finally:
        if cur is not None:
            cur.close()
        if conn is not None:
            conn.close()


def cleanup_duplicate_tables(cur) -> None:
    """Drop all redundant duplicate and legacy tables."""
    duplicate_tables = (
        "address_input",
        "cover_input",
        "customer_input",
        "nominee_input",
        "vehicle_input",
        "scrape_session",
        "scrape_input",
        "vehicle_coverage",
    )
    log.info("Cleaning up duplicate tables: %s", duplicate_tables)
    for tbl in duplicate_tables:
        try:
            cur.execute(
                pg_sql.SQL("DROP TABLE IF EXISTS {} CASCADE;").format(pg_sql.Identifier(tbl))
            )
        except Exception as exc:
            log.warning("Could not drop %s: %s", tbl, exc)


def create_tables() -> None:
    cfg = get_pg_config()
    db_name = cfg["dbname"]
    log.info("Creating/verifying normalized schema in '%s' ...", db_name)
    conn = connect_direct()
    cur = conn.cursor()
    try:
        # 1. Ensure the Canonical Relational Tables exist
        canonical_tables = [
            (CREATE_AUTOMATION_CONFIG_SQL, "automation_config"),
            (CREATE_INSURANCE_QUOTE_SQL,   "insurance_quote"),
            (CREATE_VEHICLE_DETAILS_SQL,   "vehicle_details"),
            (CREATE_COVER_DETAILS_SQL,     "cover_details"),
            (CREATE_CUSTOMER_DETAILS_SQL,  "customer_details"),
            (CREATE_NOMINEE_DETAILS_SQL,   "nominee_details"),
            (CREATE_ADDRESS_DETAILS_SQL,   "address_details"),
            (CREATE_PREMIUM_DETAILS_SQL,   "premium_details"),
        ]

        for sql_stmt, name in canonical_tables:
            cur.execute(sql_stmt)
            conn.commit()
            log.info("Relational Table '%s' created / verified.", name)

        # Ensure all columns exist on insurance_quote in case table was created earlier
        cur.execute("""
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS automation_config_id INTEGER REFERENCES automation_config(id) ON DELETE SET NULL;
            ALTER TABLE vehicle_details ADD COLUMN IF NOT EXISTS idv TEXT;
            ALTER TABLE cover_details ADD COLUMN IF NOT EXISTS nil_depreciation_first_time BOOLEAN;
            ALTER TABLE cover_details ADD COLUMN IF NOT EXISTS helmet_cover BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS click_get_coverage_details BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS click_calculate_premium BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS continue_to_buy BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS validate_customer BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS upload_document BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS upload_doc_type TEXT;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS upload_doc_path TEXT;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS save_proposal BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS proceed_to_payment BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS is_active BOOLEAN;
            ALTER TABLE insurance_quote ADD COLUMN IF NOT EXISTS notes TEXT;

            ALTER TABLE insurance_quote ALTER COLUMN business_type DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN customer_type DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN continue_to_buy DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN validate_customer DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN upload_document DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN upload_doc_type DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN upload_doc_path DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN save_proposal DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN proceed_to_payment DROP DEFAULT;
            ALTER TABLE insurance_quote ALTER COLUMN is_active DROP DEFAULT;

            ALTER TABLE vehicle_details ALTER COLUMN fuel_type DROP DEFAULT;
            ALTER TABLE vehicle_details ALTER COLUMN is_new_vehicle DROP DEFAULT;
            ALTER TABLE vehicle_details ALTER COLUMN ncb_eligibility DROP DEFAULT;
            ALTER TABLE vehicle_details ALTER COLUMN discount_percent DROP DEFAULT;

            ALTER TABLE cover_details ALTER COLUMN basic_od DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN non_electrical_accessories DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN electrical_accessories DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN geo_extension DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN driving_tuition DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN fibre_glass_tank DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN voluntary_deductible DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN anti_theft_device DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN specially_designed DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN automobile_association DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN tppd DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN tppd_limit DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN basic_liability DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN pa_to_owner_driver DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN cpa_tenure DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN pa_to_named_passenger DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN pa_to_unnamed_passenger DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN pa_to_paid_driver DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN liability_to_paid_driver DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN liability_to_employees DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN nil_depreciation DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN electric_motor_protect DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN ev_battery_protection DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN ev_charger_cover DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN hospi_cash_30 DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN hospi_cash_15 DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN emergency_medical DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN assistance_cover_tw_shield DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN assistance_cover_tw DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN assistance_cover_24x7 DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN key_protect DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN daily_allowance_7days DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN emi_protection DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN helmet_cover DROP DEFAULT;
            ALTER TABLE cover_details ALTER COLUMN is_side_car DROP DEFAULT;

            ALTER TABLE customer_details ALTER COLUMN gender DROP DEFAULT;
            ALTER TABLE customer_details ALTER COLUMN occupation DROP DEFAULT;
            ALTER TABLE customer_details ALTER COLUMN marital_status DROP DEFAULT;
            ALTER TABLE customer_details ALTER COLUMN nationality DROP DEFAULT;
            ALTER TABLE customer_details ALTER COLUMN registered_gst DROP DEFAULT;
            ALTER TABLE customer_details ALTER COLUMN related_party DROP DEFAULT;
            ALTER TABLE nominee_details ALTER COLUMN nominee_relation DROP DEFAULT;
            ALTER TABLE address_details ALTER COLUMN perm_same_as_comm DROP DEFAULT;
            CREATE INDEX IF NOT EXISTS idx_insurance_quote_active ON insurance_quote (is_active, created_at DESC);
        """)
        conn.commit()

        # Preserve the IDV exposed by the previous complete-quote view when
        # moving the input IDV into vehicle_details.
        cur.execute("""
            UPDATE vehicle_details v
            SET idv = p.idv
            FROM premium_details p
            WHERE p.quote_id = v.quote_id
              AND v.idv IS NULL
              AND p.idv IS NOT NULL;
        """)
        conn.commit()

        # 2. Views (drop first so column order/names can be updated cleanly)
        cur.execute("DROP VIEW IF EXISTS v_scrape_input_flat CASCADE;")
        cur.execute("DROP VIEW IF EXISTS v_complete_insurance_quote CASCADE;")
        conn.commit()
        cur.execute(CREATE_COMPLETE_QUOTE_VIEW_SQL)
        cur.execute(CREATE_FLAT_INPUT_VIEW_SQL)
        conn.commit()
        log.info("Views created / replaced.")

        # 3. Drop redundant duplicate tables
        cleanup_duplicate_tables(cur)
        conn.commit()

        # 4. Report table count
        cur.execute("""
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema='public' AND table_type='BASE TABLE'
            ORDER BY table_name;
        """)
        remaining = [r[0] for r in cur.fetchall()]
        log.info("Active Canonical Tables in DB (%d): %s", len(remaining), ", ".join(remaining))

    except Exception as exc:
        conn.rollback()
        log.error("Schema creation failed: %s", exc)
        raise RuntimeError(f"Schema creation failed: {exc}") from exc
    finally:
        cur.close()
        conn.close()


def setup_database() -> None:
    """Create DB and schema. Raises RuntimeError on failure."""
    create_database()
    create_tables()


if __name__ == "__main__":
    print("\n" + "=" * 70)
    print("  Insurance Scraper — Clean 7-Table Relational Schema Setup")
    print("=" * 70)
    try:
        setup_database()
    except Exception as exc:
        print(f"  [ERROR] {exc}", file=sys.stderr)
        sys.exit(1)
    print("  [OK] Setup complete!")
