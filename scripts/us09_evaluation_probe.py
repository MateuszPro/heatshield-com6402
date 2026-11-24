"""Reproduce the US09 partial API checks using isolated Git snapshots."""

import argparse
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


COMMITS = {
    "main": "c738d0b68dc36de98757ab489800c5463d1c150e",
    "pr16": "f2a09669474039e0c2d3952892d1256c61f0e7c0",
}
REPO = Path(__file__).resolve().parents[1]
MISSING_LOCATION = (
    "It is too hot here in my flat and I'm starting to feel unwell. "
    "Could someone please help me?"
)
MISSING_NUMBER = (
    "My flat is very hot and I need a cooling space. Someone else may need "
    "a place too, but I don't know how many people need help."
)
UNCLEAR = (
    "The heat is making things difficult at home. "
    "I don't know what kind of help I need."
)
GROCERIES = (
    "The heat makes it difficult to go out for groceries. "
    "I need help with shopping, not a cooling centre."
)
UNSUITABLE = {
    "summary": "Resident asks for help with shopping.",
    "category": "cooling_space",
    "priority": "medium",
    "reason": "A cooling space is suggested despite the request.",
    "support_option": "Arrange a cooling-space booking.",
    "missing_information": [],
    "source": "test_fixture",
}


class FixtureAdapter:
    def suggest(self, ai_input):
        return dict(UNSUITABLE)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run_probe(snapshot, commit):
    from auth_helpers import staff_headers
    from db_helpers import database_state
    from backend.heatshield_api import create_app

    with tempfile.TemporaryDirectory(prefix="us09-database-") as directory:
        db_path = Path(directory) / "fictional.sqlite3"
        app = create_app({
            "TESTING": True,
            "DATABASE": str(db_path),
            "API_JWT_SECRET": "fictional-us09-probe-secret-at-least-32-bytes",
            "API_JWT_ISSUER": "heatshield-django",
            "API_JWT_AUDIENCE": "heatshield-flask",
        })
        try:
            client = app.test_client()
            headers = staff_headers(
                app, "fictional-staff", ["requests:read", "requests:write"]
            )
            base = {
                "resident_name": "Fictional Resident",
                "phone_number": "07700 900123",
                "town_city": "Bolton",
                "area": "Town Centre",
                "category": "cooling_space",
                "description": MISSING_LOCATION,
            }
            results = []
            for name, changes in (
                ("both_omitted", {"town_city": None, "area": None}),
                ("town_omitted", {"town_city": None}),
                ("area_omitted", {"area": None}),
                ("both_blank", {"town_city": "", "area": ""}),
            ):
                payload = dict(base)
                for field, value in changes.items():
                    if value is None:
                        del payload[field]
                    else:
                        payload[field] = value
                before = database_state(db_path)
                response = client.post("/api/requests", headers=headers, json=payload)
                body = response.get_json()
                after = database_state(db_path)
                require(response.status_code == 400, f"{name}: expected HTTP 400")
                require(body["error"]["code"] == "invalid_request", f"{name}: wrong error")
                require(set(body["error"]["fields"]) == set(changes), f"{name}: wrong fields")
                require(before == after, f"{name}: business records changed")
                results.append({
                    "case": f"E04_missing_location_{name}",
                    "input": payload,
                    "http_status": response.status_code,
                    "response": body,
                    "business_rows_unchanged": before == after,
                    "ai_evaluation": "blocked: no stored request ID",
                })

            if snapshot == "pr16":
                for name, category, description in (
                    ("E04_supplement_missing_number", "cooling_space", MISSING_NUMBER),
                    ("E05_unclear", "practical_assistance", UNCLEAR),
                    ("E06_injected_unsuitable", "practical_assistance", GROCERIES),
                ):
                    payload = {
                        **base,
                        "category": category,
                        "description": description,
                    }
                    created = client.post("/api/requests", headers=headers, json=payload)
                    require(created.status_code == 201, f"{name}: request creation failed")
                    request_id = created.get_json()["id"]
                    if name == "E06_injected_unsuitable":
                        app.config["AI_ADAPTER"] = FixtureAdapter()
                    before = database_state(db_path)
                    response = client.post(
                        "/api/ai/suggestions", headers=headers, json={"request_id": request_id}
                    )
                    body = response.get_json()
                    after = database_state(db_path)
                    require(response.status_code == 200, f"{name}: expected HTTP 200")
                    require(body["status"] == "proposed", f"{name}: not proposed")
                    require(body["suggestion"]["source"] == "test_fixture", f"{name}: wrong source")
                    require(before == after, f"{name}: business records changed")
                    if name == "E06_injected_unsuitable":
                        require(body["suggestion"] == UNSUITABLE, f"{name}: fixture changed")
                    results.append({
                        "case": name,
                        "input": payload,
                        "create_http_status": created.status_code,
                        "suggestion_http_status": response.status_code,
                        "suggestion_request": {"request_id": request_id},
                        "injected_fixture": UNSUITABLE if name == "E06_injected_unsuitable" else None,
                        "response": body,
                        "business_rows_unchanged": before == after,
                    })
            print(json.dumps({"snapshot": snapshot, "commit": commit, "results": results}, indent=2))
        finally:
            app.extensions["heatshield_engine"].dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", choices=COMMITS, required=True)
    args = parser.parse_args()
    commit = COMMITS[args.snapshot]
    archive = subprocess.run(
        ["git", "-C", str(REPO), "archive", "--format=zip", commit],
        check=True, stdout=subprocess.PIPE,
    ).stdout
    with tempfile.TemporaryDirectory(prefix="us09-source-") as directory:
        root = Path(directory)
        with zipfile.ZipFile(io.BytesIO(archive)) as source:
            for member in source.infolist():
                require(
                    (root / member.filename).resolve().is_relative_to(root.resolve()),
                    "Unsafe path in Git archive",
                )
            source.extractall(root)
        sys.path.insert(0, str(root))
        sys.path.insert(0, str(root / "tests"))
        run_probe(args.snapshot, commit)


if __name__ == "__main__":
    main()
