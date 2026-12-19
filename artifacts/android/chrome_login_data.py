name = "Chrome Login Data"
app_group_label = "Chrome"
group_sort_key = 10
description = (
    "Chrome's saved-password manager (app_chrome/Default/Login Data, "
    "the `logins` table) -- genuinely different from Chrome Autofill: "
    "this table DOES carry a real site column (origin_url/signon_realm), "
    "no inference needed. Every row is one of three real, distinct "
    "meanings, decoded here into login_type rather than left for the "
    "examiner to work out from raw flags -- confirmed against this "
    "project's own real Android 14 JoshHickman data, where all three "
    "actually occur: "
    "'Blacklisted (never save)' -- blacklisted_by_user=1, meaning "
    "Chrome's own save-password prompt appeared on this site and the "
    "user explicitly declined; NOT a saved credential at all, but still "
    "real evidence the user encountered a login form there. "
    "'Federated login' -- federation_url is set (e.g. \"Sign in with "
    "Google\"): the account IS real and username_value is often "
    "populated, but there is no local password to store, by design -- "
    "an empty password_value here is expected, not a decryption gap. "
    "'Saved password' -- password_value actually has bytes. "
    "password_value itself is NEVER decrypted or shown here: on every "
    "Chrome platform it's OS-encrypted (Android Keystore-backed), and "
    "that key material isn't part of a filesystem-level FFS extraction "
    "-- has_password just reports whether a real encrypted blob is "
    "present, honestly stating what could and couldn't be recovered "
    "rather than guessing or fabricating a plaintext value. "
    "origin_url for an app-affiliated credential (not a website at all) "
    "reads \"android://<hash>@<package.name>/\" -- Chrome's own Digital "
    "Asset Links affiliation encoding, confirmed on real data (this "
    "case's own com.facebook.orca and com.pinterest rows) -- shown "
    "as-is rather than decoded further, since the hash itself carries "
    "no recoverable meaning. scheme_label is decoded from Chromium's own "
    "password_manager::PasswordForm::Scheme enum (kHtml/kBasic/kDigest/"
    "kOther/kUsernameOnly)."
)
app_path = "data/data/com.android.chrome"
files = {
    "login_data": "app_chrome/Default/Login Data",
}
optional_files = {
    "login_data_journal": "app_chrome/Default/Login Data-journal",
}

timestamp_fields = {
    "date_created": "webkit_us",
    "date_last_used": "webkit_us",
    "date_password_modified": "webkit_us",
}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'date_created': {'meaning': 'Saved login created (Login Data '
                                               'logins.date_created)',
                                    'event_name': 'Login saved',
                                    'app_name': 'Chrome',
                                    'detail': ['origin_url', 'username_value']},
                   'date_last_used': {'meaning': 'Saved login last filled (logins.date_last_used)',
                                      'event_name': 'Login used',
                                      'app_name': 'Chrome',
                                      'detail': ['origin_url', 'username_value']},
                   'date_password_modified': {'meaning': 'Saved password changed '
                                                         '(logins.date_password_modified)',
                                              'event_name': 'Saved password changed',
                                              'app_name': 'Chrome',
                                              'detail': ['origin_url', 'username_value']}}
core_fields = ["login_type", "origin_url", "username_value", "date_created"]

record_source = {
    "label": "Login Entry",
    "file_key": "login_data",
    "table": "logins",
    "rowid_fields": ["raw_rowid", "id"],
}

_SCHEME_LABELS = {
    0: "kHtml", 1: "kBasic", 2: "kDigest", 3: "kOther", 4: "kUsernameOnly",
}


def _login_type(blacklisted, federation_url, has_password) -> str:
    if blacklisted:
        return "Blacklisted (never save)"
    if federation_url:
        return "Federated login"
    if has_password:
        return "Saved password"
    return "Saved login (no password stored)"

# The SQLite recipe (sql_recipe): the shared code runs this query; the
# login type is worked out below from three of its values.
sql_file = "login_data"
sql_query = """
    SELECT origin_url, signon_realm, username_value, federation_url,
           COALESCE(length(password_value), 0) > 0 AS has_password, scheme AS _scheme,
           blacklisted_by_user AS _blacklisted, times_used, date_created, date_last_used,
           date_password_modified, rowid AS raw_rowid, id
    FROM logins
"""
sql_labels = {"has_password": ("has_password", {0: False, 1: True}),
              "scheme_label": ("_scheme", {**_SCHEME_LABELS, "*": "[unknown scheme: {}]"})}


def run(paths):
    from sql_recipe import sql_report_rows, without_working_columns
    rows = sql_report_rows(paths, globals())
    for r in rows:
        r["login_type"] = _login_type(r["_blacklisted"], r["federation_url"], r["has_password"])
    return without_working_columns(rows)
