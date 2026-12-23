"""Validate API responses against openapi.yaml (and the data-model schema it points to)."""

import json
from pathlib import Path
from typing import Any

import httpx
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012


class Checker:
    """Asserts that objects and responses match the schemas in the spec folder."""

    def __init__(self, spec_dir: Path) -> None:
        self.api = yaml.safe_load((spec_dir / "openapi.yaml").read_text())
        dm = json.loads((spec_dir / "data-model.schema.json").read_text())
        dm.pop("$id", None)  # so relative refs resolve against the file name
        self.base = "https://telltale.invalid/spec/"
        self.registry = Registry().with_resources(
            [
                (
                    self.base + "openapi.yaml",
                    Resource.from_contents(self.api, default_specification=DRAFT202012),
                ),
                (
                    self.base + "data-model.schema.json",
                    Resource.from_contents(dm, default_specification=DRAFT202012),
                ),
            ]
        )

    def _validator(self, ref: str) -> Draft202012Validator:
        return Draft202012Validator({"$ref": self.base + ref}, registry=self.registry)

    def errors(self, obj: Any, ref: str) -> list[str]:
        """Return the validation errors of `obj` against the schema at `ref` (empty = valid)."""
        return [
            f"{'/'.join(map(str, e.absolute_path))}: {e.message}"
            for e in self._validator(ref).iter_errors(obj)
        ]

    def component(self, obj: Any, name: str) -> None:
        """Assert `obj` matches components.schemas.<name> in openapi.yaml."""
        errs = self.errors(obj, f"openapi.yaml#/components/schemas/{name}")
        assert not errs, f"{name}: " + "; ".join(errs[:5])

    def model(self, obj: Any, name: str) -> None:
        """Assert `obj` matches $defs.<name> in data-model.schema.json."""
        errs = self.errors(obj, f"data-model.schema.json#/$defs/{name}")
        assert not errs, f"{name}: " + "; ".join(errs[:5])

    def response(self, resp: httpx.Response, path: str, method: str = "get") -> None:
        """Assert a JSON response matches the documented schema for its status code."""
        status = str(resp.status_code)
        op = self.api["paths"][path][method.lower()]
        r = op["responses"].get(status)
        assert r is not None, (
            f"{method.upper()} {path} answered {status}, which openapi.yaml does not list"
        )
        if "$ref" in r:
            r = self.api["components"]["responses"][r["$ref"].rsplit("/", 1)[1]]
        content = r.get("content", {}).get("application/json")
        if content:
            ptr_path = path.replace("~", "~0").replace("/", "~1")
            if "$ref" in op["responses"][status]:
                ref = f"openapi.yaml#/components/responses/{op['responses'][status]['$ref'].rsplit('/', 1)[1]}/content/application~1json/schema"
            else:
                ref = f"openapi.yaml#/paths/{ptr_path}/{method.lower()}/responses/{status}/content/application~1json/schema"
            errs = self.errors(resp.json(), ref)
            assert not errs, f"{method.upper()} {path} {status}: " + "; ".join(errs[:5])
