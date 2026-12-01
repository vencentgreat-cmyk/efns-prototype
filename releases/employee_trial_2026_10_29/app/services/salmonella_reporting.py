"""Build the dedicated Salmonella Test report."""

from __future__ import annotations

import pandas as pd

from data.constants import UNASSIGNED_LABEL
from data.repositories.base import BaseRepository


SALMONELLA_TESTING_NOTICE = (
    "Notification of Testing",
    "This is to notify you of the Salmonella Enteritidis testing at the farm noted below.",
    "Please note: Per EFNS Board motion eggs from the sampled barns cannot go to the table market from the sample date until a negative Salmonella enteritidis result is received.",
    "This includes Farm Gate sales.",
    "Notification of results will be forwarded upon receipt from the lab. Notifications will be provided by EFNS",
)


def build_salmonella_report(repo: BaseRepository, **filters) -> pd.DataFrame:
    # Accept obsolete caller kwargs without retaining the removed report filter.
    filters.pop("invoice_number", None)
    filters.pop("permit_number", None)
    tests = repo.get_salmonella_tests(**filters)
    columns = [
        "Account",
        "Facility",
        "Flock Number",
        "Permit Number",
        "Testing Date",
        "Test Result",
        "Inspector",
        "Number of Samples",
        "Date Received",
        "Results Date",
        "Case/File Number",
        "Comments",
    ]
    if tests.empty:
        return pd.DataFrame(columns=columns)

    flocks = repo.get_flocks()[
        ["FLOCK_ID", "FACILITY_ID", "FLOCK_NUMBER"]
    ]
    accounts = repo.get_accounts()[["ACCOUNT_ID", "ORGANIZATION_NAME"]]
    facilities = repo.get_facilities()[["FACILITY_ID", "FACILITY_NAME"]]
    result = tests.merge(flocks, on="FLOCK_ID", how="left")
    result = result.merge(accounts, on="ACCOUNT_ID", how="left")
    result = result.merge(facilities, on="FACILITY_ID", how="left")
    result["FACILITY_NAME"] = result["FACILITY_NAME"].fillna(UNASSIGNED_LABEL)
    mapping = {
        "ORGANIZATION_NAME": "Account",
        "FACILITY_NAME": "Facility",
        "FLOCK_NUMBER": "Flock Number",
        "PERMIT_NUMBER": "Permit Number",
        "TESTING_DATE": "Testing Date",
        "TEST_RESULT": "Test Result",
        "INSPECTOR": "Inspector",
        "NUMBER_OF_SAMPLES": "Number of Samples",
        "DATE_RECEIVED": "Date Received",
        "DATE_RESULT_SENT": "Results Date",
        "CASE_FILE_NUMBER": "Case/File Number",
        "COMMENTS": "Comments",
    }
    result = result.rename(columns=mapping)
    for column in columns:
        if column not in result:
            result[column] = None
    return result[columns]
