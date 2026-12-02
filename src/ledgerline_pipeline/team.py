"""Routing directory: account executives, account managers, support agents and known competitors."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


class Person(BaseModel):
    name: str
    email: str
    hubspot_owner_id: str


class AccountExecutive(Person):
    booking_url: str
    segment: Literal["smb", "mid_market"]


class Competitor(BaseModel):
    name: str
    domains: list[str] = Field(default_factory=list)


def _pick(people: list, key: str):
    """Stable choice: the same lead always lands on the same person, and load spreads evenly."""
    if not people:
        raise ValueError("no people configured for this role")
    return people[int(hashlib.sha256(key.lower().encode()).hexdigest(), 16) % len(people)]


class Team(BaseModel):
    account_executives: list[AccountExecutive]
    account_managers: list[Person]
    default_account_manager: Person
    support_agents: list[Person]
    competitors: list[Competitor] = Field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> Team:
        with open(path, "rb") as f:
            return cls.model_validate(tomllib.load(f))

    def account_executive_for(self, employees: int | None, key: str) -> AccountExecutive:
        """Sales playbook: under 200 staff -> Nick or Leila; 200 and over -> Owen or Grace. Unknown size -> SMB."""
        segment = "mid_market" if employees is not None and employees >= 200 else "smb"
        return _pick([ae for ae in self.account_executives if ae.segment == segment], key)

    def account_executive_by_owner(self, hubspot_owner_id: str | None) -> AccountExecutive | None:
        return next((ae for ae in self.account_executives
                     if hubspot_owner_id and ae.hubspot_owner_id == str(hubspot_owner_id)), None)

    def find_account_manager(self, name_or_owner_id: str) -> Person | None:
        """An account manager (or the default one) by name, case-insensitive, or by HubSpot owner ID."""
        key = name_or_owner_id.strip().lower()
        return next((p for p in [*self.account_managers, self.default_account_manager]
                     if key and (p.name.lower() == key or p.hubspot_owner_id == key)), None)

    def account_manager(self, name: str | None) -> Person:
        if name:
            for am in self.account_managers:
                if am.name.lower() == name.lower():
                    return am
        return self.default_account_manager

    def support_agent_for(self, key: str) -> Person:
        return _pick(self.support_agents, key)

    def _everyone(self) -> list[Person]:
        return [*self.account_executives, *self.account_managers, self.default_account_manager, *self.support_agents]

    def owner_name(self, hubspot_owner_id: str | None) -> str | None:
        return next((p.name for p in self._everyone() if hubspot_owner_id and p.hubspot_owner_id == hubspot_owner_id),
                    None)

    def owner_ids_by_name(self) -> dict[str, str]:
        return {p.name: p.hubspot_owner_id for p in self._everyone()}

    def competitor_for(self, company: str, domain: str) -> Competitor | None:
        name = company.strip().lower()
        for c in self.competitors:
            if (domain and domain.lower() in c.domains) or (name and c.name.lower() in name.split()):
                return c
        return None
