"""
Public app update manifest for the Android APK in-app updater.
"""

from fastapi import APIRouter

router = APIRouter(tags=["App Update"])

# Bump these when you publish a new APK, then redeploy the API.
# Prefer a direct HTTPS APK URL (Vercel /releases or GitHub Release asset).
APP_UPDATE = {
    "versionCode": 21,
    "versionName": "1.2.18",
    "apkUrl": "https://github.com/officialhariprasath/FinanceFlow/releases/download/v1.2.18/FinanceFlow-v1.2.18.apk",
    "notes": "Borrower form: agents respect Settings required flags; guarantor/reference step always shown when Collect is enabled; Continue no longer skips step 3 on mobile.",
    "force": False,
}


@router.get("/app/update")
def get_app_update():
    return APP_UPDATE
