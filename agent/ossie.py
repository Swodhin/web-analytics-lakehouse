"""Reads the Ossie model for the AI analyst.

Names, definitions, synonyms, joins and metric formulas all come from
semantic/ga_analytics.ossie.yaml. Nothing in agent/ repeats them, so a metric
changed in that file changes here too.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

import sqlglot
import yaml
from sqlglot import exp

from semantic.build_powerbi import MEASURE_FORMATS
from semantic.publish_serving import OSSIE_MODEL


class QuestionError(ValueError):
    """Something in a request is wrong. The text tells the language model how to fix it."""


@dataclass
class Field:
    dataset: str
    name: str
    column: str
    datatype: str
    description: str
    synonyms: list[str]
    hidden: bool

    @property
    def sql(self) -> str:
        return f"{self.dataset}.{self.column}"


@dataclass
class Metric:
    name: str
    sql: str
    dataset: str
    description: str
    synonyms: list[str]
    format: str
    latest_month_only: bool  # has its own fixed months, made for the Power BI cards

    @property
    def is_rate(self) -> bool:
        return "%" in self.format


@dataclass
class Dataset:
    name: str
    table: str  # the gold table
    description: str
    synonyms: list[str]
    fields: dict[str, Field] = field(default_factory=dict)


def _text(value: str | None) -> str:
    return " ".join((value or "").split())


def _synonyms(item: dict) -> list[str]:
    return list((item.get("ai_context") or {}).get("synonyms") or [])


class Ossie:
    def __init__(self, path: Path = OSSIE_MODEL):
        raw = path.read_bytes()
        model = yaml.safe_load(raw)
        self.name = model["name"]
        # The start of the file's checksum: a different file always has a different version.
        # Line endings are evened out, so Windows and Linux show the same version.
        digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()[:8]
        self.version = f"{self.name}@{digest} (Ossie {model['version']})"
        self.datasets: dict[str, Dataset] = {}
        for d in model["datasets"]:
            # The source is serving.<table>, which is a copy of gold.<table>. The analyst reads gold.
            dataset = Dataset(d["name"], d["source"].split(".")[1], _text(d.get("description")), _synonyms(d))
            for f in d["fields"]:
                hidden = bool((f.get("extended_metadata") or {}).get("hidden"))
                dataset.fields[f["name"]] = Field(
                    d["name"],
                    f["name"],
                    f["expression"]["sql"],
                    f["datatype"],
                    _text(f.get("description")),
                    _synonyms(f),
                    hidden,
                )
            self.datasets[d["name"]] = dataset
        self.joins = {
            (r["from"], r["to"]): list(zip(r["from_columns"], r["to_columns"], strict=True))
            for r in model["relationships"]
        }
        self.metrics: dict[str, Metric] = {}
        for m in model["metrics"]:
            tree = sqlglot.parse_one(m["expression"]["sql"], read="duckdb")
            used = {c.table for c in tree.find_all(exp.Column)} & set(self.datasets)
            if len(used) != 1:
                raise ValueError(f"metric {m['name']}: expected one dataset, found {sorted(used)}")
            self.metrics[m["name"]] = Metric(
                m["name"],
                m["expression"]["sql"],
                used.pop(),
                _text(m.get("description")),
                _synonyms(m),
                MEASURE_FORMATS.get(m["name"], "#,0.##"),
                latest_month_only=tree.find(exp.Select) is not None,
            )

    def governed_metrics(self) -> list[Metric]:
        return [m for m in self.metrics.values() if not m.latest_month_only]

    def date_field(self, dataset: str) -> Field:
        """The date column of a fact: the one that joins to the dates dataset."""
        ((column, _),) = self.joins[(dataset, "dates")]
        return self.datasets[dataset].fields[column]

    def metric(self, name: str) -> Metric:
        wanted = name.strip().lower()
        found = self.metrics.get(wanted)
        if found is None:
            matches = [
                m
                for m in self.governed_metrics()
                if wanted in (s.lower() for s in m.synonyms)
                or wanted.replace(" ", "_") in (m.name, m.name.removesuffix("_count"))
            ]
            if len(matches) != 1:
                names = ", ".join(m.name for m in self.governed_metrics())
                raise QuestionError(f"There is no metric '{name}'. Metrics: {names}")
            found = matches[0]
        if found.latest_month_only:
            raise QuestionError(
                f"'{name}' only works for the newest month. Use the plain metric with start_date and "
                "end_date, and compare_start_date and compare_end_date for a change."
            )
        return found

    def dimension(self, name: str) -> Field:
        """Find a visible field by name, by dataset.name or by synonym."""
        wanted = name.strip().lower()
        fields = [f for d in self.datasets.values() for f in d.fields.values() if not f.hidden]
        for same in (
            lambda f: wanted in (f.name, f.sql),
            lambda f: wanted in (s.lower() for s in f.synonyms) or wanted.replace(" ", "_") == f.name,
        ):
            matches = [f for f in fields if same(f)]
            if len(matches) == 1:
                return matches[0]
            if matches:
                options = ", ".join(f.sql for f in matches)
                raise QuestionError(f"'{name}' can mean several fields: {options}. Pick one.")
        raise QuestionError(f"There is no field '{name}'. Use describe_dataset to see the fields.")

    def catalogue(self) -> str:
        """The short list that goes into the prompt, so most questions need one tool call."""
        lines = ["METRICS (synonyms)"]
        for d in self.datasets.values():
            metrics = [m for m in self.governed_metrics() if m.dataset == d.name]
            if not metrics:
                continue
            groups = [to for (source, to) in self.joins if source == d.name]
            lines.append(f"From {d.name}, can be split by {', '.join([d.name, *groups])}:")
            lines += [f"- {m.name}" + (f" ({', '.join(m.synonyms)})" if m.synonyms else "") for m in metrics]
        lines.append("FIELDS to split or filter by")
        for d in self.datasets.values():
            names = [
                f.name + ("?" if f.datatype == "Boolean" else "") for f in d.fields.values() if not f.hidden
            ]
            lines.append(f"- {d.name}: {', '.join(names)}")
        return "\n".join(lines)
