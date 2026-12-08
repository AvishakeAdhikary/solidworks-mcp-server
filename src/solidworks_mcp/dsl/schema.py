"""The plan schema: pydantic v2 models, every one ``extra="forbid"``.

Top level::

    version: 1
    document: {type: part, mode: new, name: bracket}
    units: mm
    parameters: {width: 80, thickness: "5mm"}
    features: [ ... ]            # one mapping per feature; ``op`` picks the model
    verification: {rebuild: true, expect: {bodies: 1}}
    execution: {stop_on_error: true, name_features: true}

Feature models live in :mod:`.registry` with the rest of each op's definition,
so adding an op is one registry entry. Values typed :data:`Expr` accept a number
or an expression string (see :mod:`.expressions`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

#: A feature id: what other features refer to, and the feature's tree name.
Id = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")]

#: A number or an expression string. Bools are rejected (``true`` is not 1).
Expr = StrictInt | StrictFloat | StrictStr

SUPPORTED_VERSIONS = (1,)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DocumentSpec(Model):
    type: Literal["part", "assembly", "drawing"] = "part"
    #: ``new`` creates a document; ``active`` builds into the open one.
    mode: Literal["new", "active"] = "new"
    name: StrictStr | None = None
    template: StrictStr | None = None


class ExecutionSpec(Model):
    stop_on_error: StrictBool = True
    #: Rename each created feature to its plan id (collisions are errors).
    name_features: StrictBool = True
    #: Force a rebuild after every step, not just at verification.
    rebuild_each: StrictBool = False


class VolumeExpectation(Model):
    value: Expr
    #: Relative tolerance, e.g. 0.01 = 1 %.
    tolerance: Annotated[float, Field(gt=0, le=1)] = 0.01


class Expectation(Model):
    bodies: Annotated[int, Field(ge=0)] | None = None
    #: Volume in plan length units cubed (``units: mm`` -> mm^3).
    volume: VolumeExpectation | None = None
    max_errors: Annotated[int, Field(ge=0)] = 0


class VerificationSpec(Model):
    rebuild: StrictBool = True
    expect: Expectation = Expectation()


class SelectorSpec(Model):
    of: Id | None = None
    select: StrictStr | None = None
    type: StrictStr | None = None
    normal: StrictStr | None = None
    direction: StrictStr | None = None
    near: Annotated[list[Expr], Field(min_length=3, max_length=3)] | None = None
    radius: Expr | None = None
    index: StrictInt | None = None
    count: Literal["one", "all"] | Annotated[int, Field(ge=1)] = "one"


class FeatureBase(Model):
    id: Id
    op: StrictStr
    #: Extra ordering constraints: run after these features.
    after: list[Id] = []


class PlanSpec(Model):
    version: StrictInt
    document: DocumentSpec = DocumentSpec()
    units: StrictStr = "mm"
    parameters: dict[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")], Expr] = {}
    #: Validated per op by the registry, so errors name the op's own fields.
    features: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=500)]
    verification: VerificationSpec = VerificationSpec()
    execution: ExecutionSpec = ExecutionSpec()
