"""External research: ABS client, safe fetching, agent run, separation from documents, routing."""

import json

import pytest

from app.config import get_settings
from app.llm import model_for
from app.rag.router import route
from app.research import abs as abs_api
from app.research import http
from tests.conftest import finish, signup

NS = ('xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message" '
      'xmlns:structure="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure" '
      'xmlns:common="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common"')

DATAFLOWS = f"""<?xml version="1.0" encoding="utf-8"?>
<message:Structure {NS}><message:Structures><structure:Dataflows>
<structure:Dataflow id="ABS_ANNUAL_ERP_LGA2024" agencyID="ABS" version="1.0.0"><common:Name xml:lang="en">ERP by LGA (2024), Age and Sex, 2001 to 2024</common:Name></structure:Dataflow>
<structure:Dataflow id="ABS_ANNUAL_ERP_LGA2025" agencyID="ABS" version="1.0.0"><common:Name xml:lang="en">ERP by LGA (2025), Age and Sex, 2001 to 2025</common:Name></structure:Dataflow>
<structure:Dataflow id="ERP_ATSI" agencyID="ABS" version="1.0.0"><common:Name xml:lang="en">Estimated resident population, Aboriginal and Torres Strait Islander peoples, sex and age groups by states and territories</common:Name></structure:Dataflow>
<structure:Dataflow id="C21_G35_LGA" agencyID="ABS" version="1.0.0"><common:Name xml:lang="en">Census 2021, G35 Household composition by number of persons usually resident, Local Government Area 2021</common:Name></structure:Dataflow>
<structure:Dataflow id="CPI" agencyID="ABS" version="2.0.0"><common:Name xml:lang="en">Consumer Price Index (CPI)</common:Name></structure:Dataflow>
</structure:Dataflows></message:Structures></message:Structure>"""


def codelist(cl_id, codes):
    items = "".join(f'<structure:Code id="{c}"><common:Name xml:lang="en">{n}</common:Name></structure:Code>' for c, n in codes)
    return f'<structure:Codelist id="{cl_id}" agencyID="ABS" version="1.0.0"><common:Name xml:lang="en">{cl_id}</common:Name>{items}</structure:Codelist>'


def dimension(dim_id, position, cl_id):
    return (f'<structure:Dimension id="{dim_id}" position="{position}"><structure:LocalRepresentation><structure:Enumeration>'
            f'<Ref id="{cl_id}" version="1.0.0" agencyID="ABS" package="codelist" class="Codelist" /></structure:Enumeration>'
            f'</structure:LocalRepresentation></structure:Dimension>')


STRUCTURE = f"""<?xml version="1.0" encoding="utf-8"?>
<message:Structure {NS}><message:Structures><structure:Codelists>
{codelist("CL_ERP", [("ERP", "Estimated Resident Population")])}
{codelist("CL_SEX", [("1", "Males"), ("2", "Females"), ("3", "Persons")])}
{codelist("CL_AGE", [("TOT", "All ages"), ("A04", "0 - 4"), ("A59", "5 - 9")])}
{codelist("CL_LGA_2025", [("AUS", "Australia"), ("10050", "Albury"), ("36910", "Toowoomba")])}
{codelist("CL_FREQ", [("A", "Annual"), ("Q", "Quarterly")])}
{codelist("CL_REGION_TYPE", [("LGA2025", "Local Government Areas (2025)"), ("STE", "States and Territories"), ("SA4", "Statistical Area Level 4")])}
</structure:Codelists><structure:DataStructures><structure:DataStructure id="ABS_ANNUAL_ERP_LGA2025" agencyID="ABS" version="1.0.0">
<structure:DataStructureComponents><structure:DimensionList id="DimensionDescriptor">
{dimension("MEASURE", 1, "CL_ERP")}{dimension("SEX", 2, "CL_SEX")}{dimension("AGE", 3, "CL_AGE")}
{dimension("ASGS_2021", 4, "CL_LGA_2025")}{dimension("REGION_TYPE", 5, "CL_REGION_TYPE")}{dimension("FREQUENCY", 6, "CL_FREQ")}
<structure:TimeDimension id="TIME_PERIOD" position="7" /></structure:DimensionList>
<structure:AttributeList id="AttributeDescriptor"><structure:Attribute id="UNIT_MEASURE"><structure:AttributeRelationship>
<structure:Dimension><Ref id="MEASURE" /></structure:Dimension></structure:AttributeRelationship></structure:Attribute></structure:AttributeList>
</structure:DataStructureComponents>
</structure:DataStructure></structure:DataStructures></message:Structures></message:Structure>"""

DATA = {"meta": {}, "errors": [], "data": {
    "structure": {"dimensions": {
        "series": [{"id": "MEASURE", "name": "Measure", "values": [{"id": "ERP", "name": "Estimated Resident Population"}]},
                   {"id": "SEX", "name": "Sex", "values": [{"id": "3", "name": "Persons"}]},
                   {"id": "AGE", "name": "Age", "values": [{"id": "TOT", "name": "All ages"}]},
                   {"id": "ASGS_2021", "name": "Region", "values": [{"id": "36910", "name": "Toowoomba"}]},
                   {"id": "FREQ", "name": "Frequency", "values": [{"id": "A", "name": "Annual"}]}],
        "observation": [{"id": "TIME_PERIOD", "values": [{"id": "2024"}, {"id": "2023"}, {"id": "2022"}, {"id": "2021"}]}]}},
    "dataSets": [{"series": {"0:0:0:0:0": {"observations": {"0": [176500], "1": [174000], "2": [172000], "3": [170000]}}}}]}}  # newest first, as the live API

PAGE = ("<html><head><title>Regional tourism snapshot</title><script>evil()</script></head><body><nav>Menu</nav>"
        "<p>" + "Visitors to the region spent $1.2 billion in the year to June. " * 8 + "</p><footer>Copyright</footer></body></html>")


@pytest.fixture
def fake_web(monkeypatch):
    requests = []

    def transport(url, headers):
        requests.append(url)
        if "/rest/dataflow" in url:
            return http.Response(url, 200, "application/xml", DATAFLOWS.encode())
        if "/rest/datastructure/" in url:
            return http.Response(url, 200, "application/xml", STRUCTURE.encode())
        if "/rest/data/" in url:
            return http.Response(url, 200, "application/json", json.dumps(DATA).encode())
        if url == "https://www.tq.com.au/redirect":
            return http.Response(url, 302, "", b"", "https://www.tq.com.au/research/snapshot")
        if url == "https://www.tq.com.au/research/snapshot":
            return http.Response(url, 200, "text/html; charset=utf-8", PAGE.encode())
        if url == "https://www.tq.com.au/bounce":
            return http.Response(url, 302, "", b"", "https://evil.example.com/steal")
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr(http, "transport", transport)
    monkeypatch.setattr(abs_api, "_dataflow_cache", None)
    return requests


# --------------------------------------------------------------------------- ABS client


def test_abs_parsing_and_key_building(fake_web):
    flows = abs_api.search_dataflows(["estimated resident population", "LGA"])
    assert flows[0]["id"] == "ABS_ANNUAL_ERP_LGA2025"  # newest edition first
    dims = abs_api.structure(flows[0])
    assert [d.id for d in dims] == ["MEASURE", "SEX", "AGE", "ASGS_2021", "REGION_TYPE", "FREQUENCY"]
    assert dims[3].is_geography and dims[3].codelist == "CL_LGA_2025"
    key, chosen, problem = abs_api.choose_codes(dims, ["Toowoomba"], ["population"])
    assert key == "ERP.3.TOT.36910..A" and problem is None  # REGION_TYPE: empty part = any type
    assert chosen["SEX"][0]["name"] == "Persons" and chosen["AGE"][0]["name"] == "All ages"
    # "area" (from LGA = local government area) must not pull in "Statistical Area" region types.
    key2, _, _ = abs_api.choose_codes(dims, ["Toowoomba"], ["estimated resident population LGA"])
    assert key2 == "ERP.3.TOT.36910..A"
    _, _, missing = abs_api.choose_codes(dims, ["Atlantis"], [])
    assert "Atlantis" in missing

    url, series = abs_api.data(flows[0], key)
    assert "ABS,ABS_ANNUAL_ERP_LGA2025,1.0.0/ERP.3.TOT.36910..A" in url and "format=jsondata" in url
    assert series[0]["labels"]["Region"] == "Toowoomba"
    assert series[0]["points"] == [("2021", 170000), ("2022", 172000), ("2023", 174000), ("2024", 176500)]


def test_abs_no_results_is_empty_not_an_error(monkeypatch):
    def transport(url, headers):
        raise http.FetchFailed("data.api.abs.gov.au answered HTTP 404")
    monkeypatch.setattr(http, "transport", transport)
    assert abs_api.data({"agency": "ABS", "id": "X", "version": "1.0.0"}, "A.B")[1] == []


# --------------------------------------------------------------------------- safe fetching


@pytest.mark.parametrize("url,message", [
    ("http://www.abs.gov.au/x", "https"),
    ("https://127.0.0.1/admin", "Local addresses|IP addresses"),
    ("https://10.0.0.5/", "IP addresses"),
    ("https://localhost:8000/api", "Local"),
    ("https://evil.example.com/", "not on the list"),
    ("https://abs.gov.au.evil.com/", "not on the list"),
])
def test_only_allowed_https_domains_are_fetched(url, message):
    with pytest.raises(http.FetchRefused, match=message):
        http.check_url(url)
    assert http.check_url("https://www.abs.gov.au/statistics") and http.check_url("https://data.api.abs.gov.au/rest/x")


def test_redirects_are_checked_and_html_is_cleaned(fake_web):
    resp = http.fetch("https://www.tq.com.au/redirect")
    assert resp.url == "https://www.tq.com.au/research/snapshot"
    title, text = http.html_to_text(resp.text())
    assert title == "Regional tourism snapshot" and "evil()" not in text and "Menu" not in text and "Copyright" not in text
    with pytest.raises(http.FetchRefused):
        http.fetch("https://www.tq.com.au/bounce")  # redirect to a domain that is not allowed


# --------------------------------------------------------------------------- research agent


def test_research_run_finds_verifies_and_stays_separate(client, auth, uploaded, fake_web):
    job = finish(client, auth, client.post("/api/research", headers=auth))
    assert job["status"] == "succeeded", job
    assert job["result"]["sources"] == 1 and job["result"]["findings"] == 1  # the invented finding is dropped
    result = client.get("/api/research", headers=auth).json()
    assert result["run"]["status"] == "succeeded"
    assert result["run"]["plan"]["topics"][0]["places"] == ["Toowoomba"]
    source = result["sources"][0]
    assert source["provider"] == "ABS" and source["source_id"] == "E1"
    assert "Toowoomba" in source["content"] and "CAGR 2021–2024 = 1.26% (calculated)" in source["content"]
    finding = result["run"]["findings"]["findings"][0]
    assert finding["citations"][0]["url"].startswith("https://data.api.abs.gov.au/rest/data/")
    assert any("Dropped a finding" in line for line in result["run"]["log"])

    # Not used for questions about the project itself ...
    calls = len(client.provider.calls)
    plain = client.post("/api/ask", json={"question": "What is the approved budget?"}, headers=auth).json()
    prompt = next(p for t, p in client.provider.calls[calls:] if t == "answer")
    assert "[E1]" not in prompt and not plain["route"]["external"]
    # ... but used when the question asks for outside context, and on request.
    calls = len(client.provider.calls)
    outside = client.post("/api/ask", json={"question": "How does the regional population compare with the budget?"},
                          headers=auth).json()
    prompt = next(p for t, p in client.provider.calls[calls:] if t == "answer")
    assert "[E1]" in prompt and "EXTERNAL" in prompt and outside["route"]["external"]
    assert client.post("/api/ask", json={"question": "What is the approved budget?", "include_external": True},
                       headers=auth).json()["route"]["external"]


def test_external_question_without_research_says_so(client, auth, uploaded):
    body = client.post("/api/ask", json={"question": "What are the official population statistics?"}, headers=auth).json()
    assert body["route"]["external"] and any("no external research has been run" in w for w in body["warnings"])


def test_manual_web_source(client, auth, uploaded, fake_web):
    added = client.post("/api/research/sources", json={"url": "https://www.tq.com.au/redirect"}, headers=auth)
    assert added.status_code == 201 and added.json()["provider"] == "web"
    refused = client.post("/api/research/sources", json={"url": "https://evil.example.com/page"}, headers=auth)
    assert refused.status_code == 400 and "allowed" in refused.json()["detail"]
    sources = client.get("/api/research", headers=auth).json()["sources"]
    assert sources[0]["title"] == "Regional tourism snapshot"
    assert client.delete(f"/api/research/sources/{sources[0]['id']}", headers=auth).status_code == 204


def test_research_permissions_and_isolation(client, auth, uploaded, fake_web):
    finish(client, auth, client.post("/api/research", headers=auth))
    other = signup(client, "other@example.com")
    assert client.get("/api/research", headers=other).json()["sources"] == []
    signup(client, "viewer@example.com")
    client.post("/api/workspaces/members", json={"email": "viewer@example.com", "role": "viewer"}, headers=auth)
    login = client.post("/api/auth/login", json={"email": "viewer@example.com", "password": "correct-horse-1"}).json()
    viewer = {"Authorization": f"Bearer {login['token']}", "X-Workspace-Id": auth["X-Workspace-Id"]}
    assert client.get("/api/research", headers=viewer).status_code == 200
    assert client.post("/api/research", headers=viewer).status_code == 403
    assert client.post("/api/research/sources", json={"url": "https://www.abs.gov.au/x"}, headers=viewer).status_code == 403


def test_web_search_is_off_by_default(client, auth, uploaded, fake_web):
    finish(client, auth, client.post("/api/research", headers=auth))
    assert not [c for c in client.provider.calls if c[0] == "search_web"]


# --------------------------------------------------------------------------- routing


def test_question_routing():
    assert route("What is the approved budget?").label == "Documents"
    r = route("What is the operating surplus in the downside scenario?")
    assert r.calculations and not r.external and "Calculations" in r.label
    assert route("Which documents conflict, and what information is missing?").analysis
    assert route("How does local population growth compare with visitor forecasts?").external
    assert not route("How does local population growth compare?", include_external=False).external


def test_model_routing(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "gemini_fast_model", "fast-model")
    monkeypatch.setattr(settings, "gemini_reasoning_model", "big-model")
    assert model_for("rewrite") == "fast-model" and model_for("rerank") == "fast-model"
    assert model_for("answer") == settings.gemini_chat_model
    assert model_for("report") == "big-model" and model_for("research_plan") == "big-model"
    monkeypatch.setattr(settings, "gemini_reasoning_model", "")
    assert model_for("workspace_analysis") == settings.gemini_chat_model  # empty: use the chat model


def test_analysis_sources_for_gap_questions(client, auth, uploaded):
    calls = len(client.provider.calls)
    body = client.post("/api/ask", json={"question": "What information is missing?"}, headers=auth).json()
    prompt = next(p for t, p in client.provider.calls[calls:] if t == "answer")
    assert body["route"]["analysis"] and "[A1]" in prompt and "Document analysis" in prompt
    assert body["model"].startswith("fake:")
