from __future__ import annotations

import gzip
import http.server
import io
import json
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from eu_us_opendata_mcp import server  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, amt: int | None = None) -> bytes:
        if amt is None or amt < 0:
            return self._payload
        return self._payload[:amt]

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _json_response(obj: dict[str, Any], *, compress: bool = False) -> _FakeHttpResponse:
    raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    if compress:
        raw = gzip.compress(raw)
    return _FakeHttpResponse(raw)


class TestDeterministicRegistries(unittest.TestCase):
    def _call_tool_rpc(self, req_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        self.assertIsNotNone(reply)
        assert reply is not None
        return reply

    def test_french_companies_sirene_deterministic(self) -> None:
        captured_urls: list[str] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            captured_urls.append(req.full_url)
            return _json_response(
                {
                    "total_results": 2,
                    "results": [
                        {
                            "siren": "794598813",
                            "nom_complet": "ACME LOGICIELS SAS",
                            "activite_principale": "62.01Z",
                            "siege": {"code_postal": "75008", "libelle_commune": "PARIS"},
                        },
                        {
                            "siren": "552100554",
                            "tva": ["FR76552100554"],
                            "nom_raison_sociale": "EXEMPLE ENERGIE SA",
                            "activite_principale": "35.11Z",
                            "siege": {"code_postal": "69003", "libelle_commune": "LYON"},
                        },
                    ],
                },
                compress=True,
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            reply = self._call_tool_rpc(
                101,
                "search_french_companies",
                {
                    "query": "acme",
                    "postal_code": "75008",
                    "department": "75",
                    "naf_code": "62.01z",
                    "est_qualiopi": True,
                    "est_rge": True,
                    "limit": 2,
                },
            )
            fallback_reply = self._call_tool_rpc(102, "search_french_companies", {})

        self.assertFalse(reply["result"]["isError"])
        data = json.loads(reply["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "DINUM/INSEE/INPI recherche-entreprises.api.gouv.fr")
        self.assertEqual(data["total_results"], 2)
        self.assertEqual(data["returned"], 2)
        first, second = data["companies"]
        self.assertEqual(first["siren"], "794598813")
        self.assertEqual(first["vat_number"], "FR14794598813")
        self.assertEqual(first["company_name"], "ACME LOGICIELS SAS")
        self.assertEqual(first["annuaire_url"], "https://annuaire-entreprises.data.gouv.fr/entreprise/794598813")
        self.assertEqual(first["pappers_url"], "https://www.pappers.fr/entreprise/794598813")
        self.assertEqual(second["vat_number"], "FR76552100554")

        parsed = urllib.parse.urlparse(captured_urls[0])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "recherche-entreprises.api.gouv.fr")
        self.assertEqual(qs["q"], ["acme"])
        self.assertEqual(qs["code_postal"], ["75008"])
        self.assertEqual(qs["departement"], ["75"])
        self.assertEqual(qs["activite_principale"], ["62.01Z"])
        self.assertEqual(qs["est_qualiopi"], ["true"])
        self.assertEqual(qs["est_rge"], ["true"])

        self.assertFalse(fallback_reply["result"]["isError"])
        fallback_qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[1]).query)
        self.assertEqual(fallback_qs["q"], ["logiciel"])

    def test_eu_public_tenders_ted_v3_deterministic(self) -> None:
        captured_requests: list[tuple[str, str, dict[str, Any]]] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            body = json.loads(req.data.decode("utf-8"))
            captured_requests.append((req.get_method(), req.full_url, body))
            return _json_response(
                {
                    "totalNoticeCount": 14,
                    "notices": [
                        {
                            "publication-number": "123456-2026",
                            "publication-date": "2026-12-01+01:00",
                            "notice-title": {"fra": ["Plateforme open data souveraine"]},
                            "buyer-name": {"eng": "Ministry of Digital Transformation"},
                            "buyer-country": ["FRA"],
                            "organisation-email-buyer": ["tenders@example.org"],
                            "organisation-tel-buyer": {"fra": "+33 1 00 00 00 00"},
                            "organisation-internet-address-buyer": ["https://buyer.example.org"],
                            "classification-cpv": ["72000000", "72200000", "72210000", "72220000", "72230000", "72240000"],
                            "deadline-receipt-tender-date-lot": ["2026-12-31+01:00"],
                        }
                    ],
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            reply = self._call_tool_rpc(
                201,
                "search_eu_public_tenders",
                {"country": "fra", "cpv_prefix": "72", "keyword": 'cloud "ia"', "days_back": 30, "limit": 3},
            )

        self.assertFalse(reply["result"]["isError"])
        method, url, body = captured_requests[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, "https://api.ted.europa.eu/v3/notices/search")
        self.assertEqual(body["scope"], "ACTIVE")
        self.assertEqual(body["limit"], 3)
        self.assertIn("buyer-country = FRA", body["query"])
        self.assertIn("classification-cpv = 72*", body["query"])
        self.assertIn('FT ~ "cloud ia"', body["query"])

        data = json.loads(reply["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "EU TED Search API v3")
        self.assertEqual(data["total_available"], 14)
        self.assertEqual(data["returned"], 1)
        tender = data["tenders"][0]
        self.assertEqual(tender["tenderId"], "123456-2026")
        self.assertEqual(tender["title"], "Plateforme open data souveraine")
        self.assertEqual(tender["buyerName"], "Ministry of Digital Transformation")
        self.assertEqual(tender["buyerCountry"], "FRA")
        self.assertEqual(tender["buyerEmail"], "tenders@example.org")
        self.assertEqual(tender["publicationDate"], "2026-12-01")
        self.assertEqual(tender["deadlineDate"], "2026-12-31")
        self.assertEqual(len(tender["cpvCodes"]), 5)
        self.assertEqual(tender["noticeUrl"], "https://ted.europa.eu/en/notice/-/detail/123456-2026")

    def test_clinical_trials_nih_v2_deterministic(self) -> None:
        captured_urls: list[str] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            captured_urls.append(req.full_url)
            return _json_response(
                {
                    "totalCount": 42,
                    "studies": [
                        {
                            "protocolSection": {
                                "identificationModule": {
                                    "nctId": "NCT09999999",
                                    "briefTitle": "Phase 3 GLP-1 Metabolic Outcome Study",
                                },
                                "statusModule": {"overallStatus": "RECRUITING"},
                                "designModule": {
                                    "phases": ["PHASE3"],
                                    "enrollmentInfo": {"count": 650},
                                },
                                "sponsorCollaboratorsModule": {
                                    "leadSponsor": {"name": "Example Clinical Research Institute"}
                                },
                                "contactsLocationsModule": {
                                    "centralContacts": [
                                        {"email": "clinical-team@example.org", "phone": "555-0101"}
                                    ]
                                },
                            }
                        }
                    ],
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            reply = self._call_tool_rpc(
                301,
                "search_clinical_trials",
                {
                    "condition": "diabetes",
                    "intervention": "semaglutide",
                    "sponsor": "Example",
                    "location": "France",
                    "status": "recruiting",
                    "limit": 1,
                },
            )

        self.assertFalse(reply["result"]["isError"])
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[0]).query)
        self.assertEqual(qs["query.cond"], ["diabetes"])
        self.assertEqual(qs["query.intr"], ["semaglutide"])
        self.assertEqual(qs["query.spons"], ["Example"])
        self.assertEqual(qs["query.locn"], ["France"])
        self.assertEqual(qs["filter.overallStatus"], ["RECRUITING"])

        data = json.loads(reply["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "NIH ClinicalTrials.gov REST API v2")
        self.assertEqual(data["total_matches"], 42)
        study = data["studies"][0]
        self.assertEqual(study["nctId"], "NCT09999999")
        self.assertEqual(study["phases"], ["PHASE3"])
        self.assertEqual(study["enrollmentCount"], 650)
        self.assertEqual(study["primaryContactEmail"], "clinical-team@example.org")
        self.assertEqual(study["studyUrl"], "https://clinicaltrials.gov/study/NCT09999999")

    def test_us_npi_providers_cms_v21_deterministic(self) -> None:
        captured_urls: list[str] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            captured_urls.append(req.full_url)
            return _json_response(
                {
                    "result_count": 1,
                    "results": [
                        {
                            "number": "1588410302",
                            "enumeration_type": "NPI-1",
                            "basic": {"first_name": "JANE", "last_name": "DOE"},
                            "addresses": [
                                {
                                    "address_purpose": "MAILING",
                                    "city": "SACRAMENTO",
                                    "state": "CA",
                                    "telephone_number": "555-0199",
                                },
                                {
                                    "address_purpose": "LOCATION",
                                    "city": "LOS ANGELES",
                                    "state": "CA",
                                    "telephone_number": "555-0102",
                                    "fax_number": "555-0103",
                                },
                            ],
                            "taxonomies": [
                                {"desc": "Internal Medicine", "primary": False},
                                {"desc": "Cardiovascular Disease", "primary": True},
                            ],
                        }
                    ],
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            exact_reply = self._call_tool_rpc(
                401,
                "search_us_npi_providers",
                {"npi_number": "1588-410-302"},
            )
            default_reply = self._call_tool_rpc(
                402,
                "search_us_npi_providers",
                {},
            )

        self.assertFalse(exact_reply["result"]["isError"])
        exact_qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[0]).query)
        self.assertEqual(exact_qs["number"], ["1588410302"])

        default_qs = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[1]).query)
        self.assertEqual(default_qs["taxonomy_description"], ["Cardiology"])
        self.assertEqual(default_qs["state"], ["CA"])
        self.assertFalse(default_reply["result"]["isError"])

        data = json.loads(exact_reply["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "U.S. CMS NPPES NPI Registry API v2.1")
        provider = data["providers"][0]
        self.assertEqual(provider["npi"], "1588410302")
        self.assertEqual(provider["providerName"], "JANE DOE")
        self.assertEqual(provider["primarySpecialty"], "Cardiovascular Disease")
        self.assertEqual(provider["city"], "LOS ANGELES")
        self.assertEqual(provider["phone"], "555-0102")
        self.assertEqual(provider["nppesUrl"], "https://npiregistry.cms.hhs.gov/provider-view/1588410302")

    def test_pubmed_europe_pmc_deterministic(self) -> None:
        captured_urls: list[str] = []

        def fake_urlopen(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            captured_urls.append(req.full_url)
            return _json_response(
                {
                    "hitCount": 1,
                    "resultList": {
                        "result": [
                            {
                                "pmid": "39966374",
                                "pmcid": "PMC11834567",
                                "doi": "10.1000/example.2026.01",
                                "title": "<b>CRISPR &amp; Base Editing</b> in Clinical Hematology",
                                "journalInfo": {"journal": {"isoabbreviation": "Lancet Haematol"}},
                                "pubYear": "2026",
                                "citedByCount": 19,
                                "isOpenAccess": "Y",
                                "authorString": "Doe J, Roe A.",
                                "affiliation": "Dept of Genetics, lead.author@example.org.",
                                "authorList": {
                                    "author": [
                                        {
                                            "authorAffiliationDetailsList": {
                                                "authorAffiliation": [
                                                    {"affiliation": "Lab A, lead.author@example.org; co.author@example.org:"}
                                                ]
                                            }
                                        }
                                    ]
                                },
                                "abstractText": "<h4>Background</h4><p>Gene &amp; cell therapy outcomes.</p>",
                                "fullTextUrlList": {
                                    "fullTextUrl": [
                                        {
                                            "availabilityCode": "OA",
                                            "documentStyle": "html",
                                            "url": "https://europepmc.org/articles/PMC11834567",
                                        },
                                        {
                                            "availabilityCode": "OA",
                                            "documentStyle": "pdf",
                                            "url": "https://europepmc.org/articles/PMC11834567?pdf=render",
                                        },
                                    ]
                                },
                            }
                        ]
                    },
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            pmid_reply = self._call_tool_rpc(
                501,
                "search_pubmed_papers",
                {
                    "query": "39966374",
                    "journal": "Lancet Haematol",
                    "pub_year_from": 2024,
                    "open_access_only": True,
                    "sort_by": "cited",
                    "limit": 1,
                },
            )
            pmcid_reply = self._call_tool_rpc(502, "search_pubmed_papers", {"query": "pmc11834567", "sort_by": "date"})
            doi_reply = self._call_tool_rpc(503, "search_pubmed_papers", {"query": "10.1000/example.2026.01"})

        self.assertFalse(pmid_reply["result"]["isError"])
        self.assertFalse(pmcid_reply["result"]["isError"])
        self.assertFalse(doi_reply["result"]["isError"])

        qs0 = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[0]).query)
        self.assertEqual(
            qs0["query"],
            ['(EXT_ID:39966374 AND SRC:MED) AND JOURNAL:"Lancet Haematol" AND PUB_YEAR:[2024 TO 2100] AND OPEN_ACCESS:Y'],
        )
        self.assertEqual(qs0["sort"], ["CITED desc"])

        qs1 = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[1]).query)
        self.assertEqual(qs1["query"], ["PMCID:PMC11834567"])
        self.assertEqual(qs1["sort"], ["P_PDATE_D desc"])

        qs2 = urllib.parse.parse_qs(urllib.parse.urlparse(captured_urls[2]).query)
        self.assertEqual(qs2["query"], ['DOI:"10.1000/example.2026.01"'])

        data = json.loads(pmid_reply["result"]["content"][0]["text"])
        self.assertEqual(data["source"], "EMBL-EBI Europe PMC & PubMed REST API")
        self.assertEqual(data["returned"], 1)
        paper = data["papers"][0]
        self.assertEqual(paper["pmid"], "39966374")
        self.assertEqual(paper["pmcid"], "PMC11834567")
        self.assertEqual(paper["title"], "CRISPR & Base Editing in Clinical Hematology")
        self.assertEqual(paper["abstractText"], "Background Gene & cell therapy outcomes.")
        self.assertEqual(paper["authorEmails"], ["lead.author@example.org", "co.author@example.org"])
        self.assertEqual(paper["freePdfUrl"], "https://europepmc.org/articles/PMC11834567?pdf=render")
        self.assertEqual(paper["pubmedUrl"], "https://pubmed.ncbi.nlm.nih.gov/39966374/")

    def test_europe_pmc_timeout_retry_recovery_and_graceful_error(self) -> None:
        # 1. Transient read timeout on first attempt recovers on retry without failing the MCP call.
        attempts = {"count": 0}

        def transient_timeout_then_ok(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError("The read operation timed out")
            return _json_response({"hitCount": 0, "resultList": {"result": []}})

        with (
            mock.patch("urllib.request.urlopen", side_effect=transient_timeout_then_ok),
            mock.patch("time.sleep") as sleep_mock,
        ):
            recovered = self._call_tool_rpc(601, "search_pubmed_papers", {"query": "EXT_ID:39966374", "limit": 1})

        self.assertEqual(attempts["count"], 2)
        sleep_mock.assert_called_once()
        self.assertFalse(recovered["result"]["isError"])

        # 2. Persistent upstream timeout returns structured MCP isError=True without crashing subsequent calls.
        persistent_attempts = {"count": 0}

        def always_timeout(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            persistent_attempts["count"] += 1
            raise TimeoutError("The read operation timed out")

        with (
            mock.patch("urllib.request.urlopen", side_effect=always_timeout),
            mock.patch("time.sleep"),
        ):
            failed = self._call_tool_rpc(602, "search_pubmed_papers", {"query": "EXT_ID:39966374", "limit": 1})

        self.assertEqual(persistent_attempts["count"], 2)
        self.assertTrue(failed["result"]["isError"])
        self.assertIn("Upstream API error: The read operation timed out", failed["result"]["content"][0]["text"])

        ping_reply = server.handle_request({"jsonrpc": "2.0", "id": 603, "method": "ping"})
        self.assertEqual(ping_reply, {"jsonrpc": "2.0", "id": 603, "result": {}})

        # 3. Non-retryable HTTP 400 fails fast in a single attempt (no retry).
        bad_req_attempts = {"count": 0}

        def bad_request_400(req: Any, timeout: float = 0) -> _FakeHttpResponse:
            bad_req_attempts["count"] += 1
            raise urllib.error.HTTPError(
                req.full_url,
                400,
                "Bad Request",
                hdrs=None,  # type: ignore[arg-type]
                fp=io.BytesIO(b'{"error":"invalid query"}'),
            )

        with (
            mock.patch("urllib.request.urlopen", side_effect=bad_request_400),
            mock.patch("time.sleep") as sleep_400_mock,
        ):
            bad_reply = self._call_tool_rpc(604, "search_pubmed_papers", {"query": "bad"})

        self.assertEqual(bad_req_attempts["count"], 1)
        sleep_400_mock.assert_not_called()
        self.assertTrue(bad_reply["result"]["isError"])
        self.assertIn("HTTP Error 400", bad_reply["result"]["content"][0]["text"])

    def test_http_json_against_local_ephemeral_server(self) -> None:
        state = {"calls": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                state["calls"] += 1
                if self.path.startswith("/transient-503") and state["calls"] == 1:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"Service Unavailable")
                    return
                payload = gzip.compress(json.dumps({"ok": True, "calls": state["calls"]}).encode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt: str, *args: Any) -> None:
                return

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            result = server._http_json(
                f"http://127.0.0.1:{port}/transient-503",
                params={"a": "1", "empty": ""},
                timeout=2.0,
                retries=1,
                backoff=0.01,
            )
            self.assertEqual(result, {"ok": True, "calls": 2})
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)

    def test_stdio_jsonrpc_error_paths_and_parse_recovery(self) -> None:
        raw_lines = [
            "{not valid json",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nonexistent_tool"}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "unknown/method"}),
        ]
        proc = subprocess.run(
            [sys.executable, "-m", "eu_us_opendata_mcp.server"],
            input="\n".join(raw_lines) + "\n",
            capture_output=True,
            text=True,
            env={"PYTHONPATH": str(ROOT / "src")},
            timeout=15,
            check=True,
        )
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(replies), 4)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(replies[2]["error"]["code"], -32601)
        self.assertIn("Unknown tool", replies[2]["error"]["message"])
        self.assertEqual(replies[3]["error"]["code"], -32601)
        self.assertIn("Method not found", replies[3]["error"]["message"])


if __name__ == "__main__":
    unittest.main()
