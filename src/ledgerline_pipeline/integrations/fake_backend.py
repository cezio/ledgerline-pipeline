"""In-memory stand-in for HubSpot, Stripe, QuickBooks, Zendesk and Slack, served through `MockTransport`.

All mocks share one state, so a customer that exists "in Stripe" also exists "in HubSpot" and "in
QuickBooks", like production. Seed it from the data room (`customers/`, `sales/leads.csv`) or use the
small built-in sample. Everything the pipeline writes (lead properties, emails, tickets, Slack messages)
is kept here for inspection.
"""

from __future__ import annotations

import csv
import itertools
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

from ..transport import MockTransport, TransportRequest, TransportResponse


@dataclass
class FakeCompany:
    id: str
    name: str
    domain: str
    is_customer: bool = False
    status: str = "active"  # for customers: active | churned
    emails: list[str] = field(default_factory=list)
    country: str = ""
    city: str = ""
    industry: str = ""
    employees: int | None = None
    owner_id: str = ""

    @property
    def is_active_customer(self) -> bool:
        return self.is_customer and self.status == "active"


SAMPLE_COMPANIES = [
    FakeCompany("C1051", "Stanhope Legal", "stanhopelegal.example", True, emails=["anika.moreau@stanhopelegal.example"],
                country="United States", industry="Law firm", employees=45, owner_id="2003"),
    FakeCompany("C1150", "Ingram Media", "ingrammedia.example", True, country="United States",
                industry="Marketing or creative agency", employees=30, owner_id="2001"),
    FakeCompany("C1318", "Corbin Malhotra Engineers", "corbinmalhotraengineer.example", True,
                emails=["omar.duarte@corbinmalhotraengineer.example"], country="United States",
                industry="Engineering consultancy", employees=120, owner_id="2002"),
    FakeCompany("C1001", "Lowell Consulting", "lowellconsulting.example", True, status="churned"),
    FakeCompany("P0001", "Acme Legal", "acmelegal.example", country="United Kingdom", city="London",
                industry="Law firm", employees=60),
    FakeCompany("P0002", "Northgate Architects", "northgatearchitects.example", country="Canada", city="Toronto",
                industry="Architecture practice", employees=350),
]

_SIZE_MID = {"1-9": 5, "10-19": 15, "20-49": 35, "50-199": 120, "200-499": 350, "500+": 600}


class FakeBackend:
    def __init__(self, companies: list[FakeCompany] | None = None):
        self.companies = list(SAMPLE_COMPANIES if companies is None else companies)
        self.contacts: dict[str, dict] = {}
        self.leads: dict[str, dict] = {}
        self.emails_sent: list[dict] = []
        self.tickets: list[dict] = []
        self.slack_messages: list[dict] = []
        self.meetings: dict[str, dict] = {}
        self.associations: list[tuple[str, str, str, str]] = []
        self._ids = itertools.count(9000)

    # ================================================================== seeding
    @classmethod
    def from_data_dir(cls, data_dir: Path, owner_ids: dict[str, str] | None = None) -> FakeBackend:
        """Customers from customers/*.csv; prospect companies (for the company lookup) from sales/leads.csv."""
        owner_ids = owner_ids or {}
        by_id: dict[str, FakeCompany] = {}
        with open(data_dir / "customers" / "customers.csv", newline="") as f:
            for r in csv.DictReader(f):
                by_id[r["customer_id"]] = FakeCompany(
                    r["customer_id"], r["name"], r["website"].lower(), True, r["status"],
                    country=r["country"], industry=r["industry"],
                    employees=int(r["employees"]) if r["employees"].isdigit() else None,
                    owner_id=owner_ids.get(r["account_manager"], ""),
                )
        contacts = data_dir / "customers" / "contacts.csv"
        if contacts.exists():
            with open(contacts, newline="") as f:
                for r in csv.DictReader(f):
                    if c := by_id.get(r["customer_id"]):
                        c.emails.append(r["email"].lower())
        companies = list(by_id.values())
        known = {c.domain for c in companies}
        leads = data_dir / "sales" / "leads.csv"
        if leads.exists():
            with open(leads, newline="") as f:
                for n, r in enumerate(csv.DictReader(f)):
                    domain = r["email"].rsplit("@", 1)[-1].lower() if "@" in r["email"] else ""
                    if not domain or domain in known or not r["company"].strip() or "mail" in domain:
                        continue
                    known.add(domain)
                    companies.append(FakeCompany(
                        f"P{n:05d}", r["company"], domain, country=r["country"],
                        employees=_SIZE_MID.get(r["company_size_reported"]),
                    ))
        return cls(companies)

    def add_inbound_lead(self, contact: dict[str, str], lead: dict[str, str] | None = None,
                         contact_id: str | None = None) -> str:
        """Create a HubSpot lead (and contact), as a website form fill would. Returns the lead ID.

        With `contact_id`, the lead is added to that existing contact and the contact's properties are updated, like
        a repeat form fill from the same person (HubSpot overwrites the contact's `message`)."""
        cid = contact_id or str(next(self._ids))
        lid = str(next(self._ids))
        created = (lead or {}).get("hs_createdate") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        if contact_id and contact_id in self.contacts:
            self.contacts[cid]["properties"].update(contact)
        else:
            self.contacts[cid] = {"id": cid, "properties": dict(contact)}
        self.leads[lid] = {
            "id": lid,
            "properties": {"hs_lead_name": contact.get("email", ""), "hs_createdate": created, **(lead or {})},
            "createdAt": created,
            "associations": {"contacts": {"results": [{"id": cid, "type": "lead_to_primary_contact"}]}},
        }
        return lid

    # ================================================================== lookups
    def by_domain(self, domain: str) -> FakeCompany | None:
        return next((c for c in self.companies if c.domain == domain.lower()), None)

    def by_email(self, email: str) -> FakeCompany | None:
        return next((c for c in self.companies if email.lower() in c.emails), None)

    def by_name(self, name: str) -> FakeCompany | None:
        return next((c for c in self.companies if c.name.lower() == name.lower()), None)

    # ================================================================== HubSpot
    def hubspot_transport(self) -> MockTransport:
        t = MockTransport()

        def _filter(req: TransportRequest) -> tuple[str, str]:
            f = req.json["filterGroups"][0]["filters"][0]
            return f["propertyName"], f["value"]

        def _company(c: FakeCompany) -> dict:
            return {"id": c.id, "properties": {
                "name": c.name, "domain": c.domain, "city": c.city, "country": c.country, "industry": c.industry,
                "numberofemployees": str(c.employees) if c.employees is not None else None,
                "lifecyclestage": "customer" if c.is_active_customer else "lead",
                "hubspot_owner_id": c.owner_id or None,
            }}

        @t.route("POST", r"/crm/v3/objects/companies/search")
        def companies(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            prop, value = _filter(req)
            c = self.by_domain(value) if prop == "domain" else self.by_name(value)
            results = [] if c is None else [_company(c)]
            return TransportResponse.from_json(200, {"total": len(results), "results": results})

        @t.route("POST", r"/crm/v3/objects/contacts/search")
        def contacts(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            _prop, value = _filter(req)
            hits = [c for c in self.contacts.values() if c["properties"].get("email", "").lower() == value.lower()]
            return TransportResponse.from_json(200, {"total": len(hits), "results": hits[:1]})

        @t.route("GET", r"/crm/v3/objects/contacts/(?P<id>[^/]+)")
        def get_contact(_req: TransportRequest, m: re.Match[str]) -> TransportResponse:
            if c := self.contacts.get(m["id"]):
                return TransportResponse.from_json(200, c)
            return TransportResponse.from_json(404, {"status": "error", "message": "Object not found"})

        def _matches(obj: dict, f: dict) -> bool:
            v = obj["properties"].get(f["propertyName"])
            op = f["operator"]
            if op == "HAS_PROPERTY":
                return v not in (None, "")
            if op == "NOT_HAS_PROPERTY":
                return v in (None, "")
            if op == "EQ":
                return str(v) == str(f["value"])
            if op == "NEQ":
                return str(v) != str(f["value"])
            if op in ("GT", "GTE", "LT", "LTE"):
                a, b = _as_ms(v), _as_ms(f["value"])
                if a is None or b is None:
                    return False
                return {"GT": a > b, "GTE": a >= b, "LT": a < b, "LTE": a <= b}[op]
            raise ValueError(f"mock search does not support operator {op}")

        @t.route("POST", r"/crm/v3/objects/leads/search")
        def search_leads(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            groups = req.json.get("filterGroups") or [{"filters": []}]
            hits = [lead for lead in self.leads.values()
                    if any(all(_matches(lead, f) for f in g["filters"]) for g in groups)]
            start, limit = int(req.json.get("after") or 0), int(req.json.get("limit", 100))
            page = [{"id": h["id"], "properties": h["properties"]} for h in hits[start:start + limit]]
            body: dict = {"total": len(hits), "results": page}
            if start + limit < len(hits):
                body["paging"] = {"next": {"after": str(start + limit)}}
            return TransportResponse.from_json(200, body)

        @t.route("GET", r"/crm/v3/objects/leads/(?P<id>[^/]+)")
        def get_lead(_req: TransportRequest, m: re.Match[str]) -> TransportResponse:
            if lead := self.leads.get(m["id"]):
                return TransportResponse.from_json(200, lead)
            return TransportResponse.from_json(404, {"status": "error", "message": "Object not found"})

        @t.route("PATCH", r"/crm/v3/objects/leads/(?P<id>[^/]+)")
        def patch_lead(req: TransportRequest, m: re.Match[str]) -> TransportResponse:
            if (lead := self.leads.get(m["id"])) is None:
                return TransportResponse.from_json(404, {"status": "error", "message": "Object not found"})
            lead["properties"].update(req.json["properties"])
            return TransportResponse.from_json(200, lead)

        @t.route("POST", r"/crm/v3/objects/meetings")
        def create_meeting(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            mid = str(next(self._ids))
            self.meetings[mid] = {"id": mid, "properties": dict(req.json["properties"])}
            return TransportResponse.from_json(201, self.meetings[mid])

        @t.route("GET", r"/crm/v4/objects/(?P<ft>[^/]+)/(?P<fid>[^/]+)/associations/(?P<tt>[^/]+)")
        def list_associations(_req: TransportRequest, m: re.Match[str]) -> TransportResponse:
            ft, fid, tt = m["ft"], m["fid"], m["tt"]
            ids: list[str] = []
            if ft == "contacts" and tt == "leads":
                ids = [lid for lid, lead in self.leads.items()
                       if any(a["id"] == fid for a in lead["associations"].get("contacts", {}).get("results", []))]
            ids += [t_id for f, f_id, t2, t_id in self.associations if (f, f_id, t2) == (ft, fid, tt)]
            return TransportResponse.from_json(200, {"results": [{"toObjectId": int(i) if i.isdigit() else i}
                                                                 for i in ids]})

        @t.route("PUT", r"/crm/v4/objects/(?P<ft>[^/]+)/(?P<fid>[^/]+)/associations/default/(?P<tt>[^/]+)/(?P<tid>[^/]+)")
        def associate(_req: TransportRequest, m: re.Match[str]) -> TransportResponse:
            self.associations.append((m["ft"], m["fid"], m["tt"], m["tid"]))
            return TransportResponse.from_json(200, {"status": "COMPLETE", "results": []})

        @t.route("POST", r"/marketing/v3/transactional/single-email/send")
        def send_email(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            self.emails_sent.append(req.json)
            now = datetime.now(UTC).isoformat()
            return TransportResponse.from_json(200, {
                "status": "COMPLETE", "sendResult": "SENT", "statusId": f"mock-{len(self.emails_sent)}",
                "requestedAt": now, "startedAt": now, "completedAt": now,
            })

        return t

    # ================================================================== Stripe
    def stripe_transport(self) -> MockTransport:
        t = MockTransport()

        def _cus(c: FakeCompany, email: str) -> dict:
            return {"id": f"cus_{c.id}", "object": "customer", "email": email, "name": c.name,
                    "metadata": {"ledgerline_customer_id": c.id}}

        @t.route("GET", r"/v1/customers/search")
        def search(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            q = unquote(req.params.get("query", ""))
            data: list[dict] = []
            if m := re.fullmatch(r"email:'(.+)'", q):
                if (c := self.by_email(m[1])) and c.is_customer:
                    data = [_cus(c, m[1])]
            elif (m := re.fullmatch(r"email~'@(.+)'", q)) and (c := self.by_domain(m[1])) and c.is_customer:
                data = [_cus(c, e) for e in (c.emails or [f"billing@{c.domain}"])]
            return TransportResponse.from_json(200, {"object": "search_result", "data": data, "has_more": False})

        @t.route("GET", r"/v1/subscriptions")
        def subs(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            cid = req.params.get("customer", "").removeprefix("cus_")
            c = next((c for c in self.companies if c.id == cid), None)
            data = [{"id": f"sub_{cid}", "status": "active", "customer": f"cus_{cid}"}] if c and c.is_active_customer else []
            return TransportResponse.from_json(200, {"object": "list", "data": data, "has_more": False})

        return t

    # ================================================================== QuickBooks
    def quickbooks_transport(self) -> MockTransport:
        t = MockTransport()

        @t.route("GET", r"/v3/company/[^/]+/query")
        def query(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            sql = req.params.get("query", "")
            if m := re.search(r"from Customer where DisplayName = '(.+)'", sql, re.I):
                c = self.by_name(m[1].replace("\\'", "'"))
                rows = [] if c is None or not c.is_customer else [
                    {"Id": c.id.removeprefix("C"), "DisplayName": c.name, "Active": c.is_active_customer}
                ]
                return TransportResponse.from_json(200, {"QueryResponse": {"Customer": rows} if rows else {}})
            return TransportResponse.from_json(200, {"QueryResponse": {}})

        return t

    # ================================================================== Zendesk
    def zendesk_transport(self) -> MockTransport:
        t = MockTransport()

        @t.route("POST", r"/api/v2/tickets\.json")
        def create(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            ticket = {"id": 70000 + len(self.tickets) + 1, "status": "new",
                      "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), **req.json["ticket"]}
            self.tickets.append(ticket)
            return TransportResponse.from_json(201, {"ticket": ticket})

        @t.route("GET", r"/api/v2/search\.json")
        def search(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            q = req.params.get("query", "")
            requester = (re.search(r"requester:(\S+)", q) or [None, ""])[1].lower()
            since = (re.search(r"created>=(\S+)", q) or [None, ""])[1]
            hits = [t for t in self.tickets
                    if t.get("requester", {}).get("email", "").lower() == requester
                    and t.get("created_at", "")[:10] >= since]
            return TransportResponse.from_json(200, {"results": hits, "count": len(hits)})

        return t

    # ================================================================== Slack
    def slack_transport(self) -> MockTransport:
        t = MockTransport()

        @t.route("POST", r"/(api/)?chat\.postMessage")
        def post(req: TransportRequest, _m: re.Match[str]) -> TransportResponse:
            self.slack_messages.append(req.json)
            return TransportResponse.from_json(200, {"ok": True, "channel": req.json["channel"],
                                                     "ts": f"{len(self.slack_messages)}.000"})

        return t


def _as_ms(value: object) -> float | None:
    """A HubSpot date value (epoch milliseconds or ISO string) as epoch milliseconds."""
    if value in (None, ""):
        return None
    s = str(value)
    if s.lstrip("-").isdigit():
        return float(s)
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000
    except ValueError:
        return None
