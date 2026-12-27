"""A small HTTP API over questions.py. It returns counts or a refusal, never a record."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from clinical.questions import BREAKDOWNS, Question, QuestionError, ask, find_codes

Condition = Annotated[str, Field(min_length=1, max_length=300)]


class CountRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "has": [
                    "diagnosis 44054006",
                    "drug metformin first age >= 18",
                    "lab 4548-4 > 5.7 % after drug metformin",
                ],
                "without": [],
                "by": None,
            }
        },
    )

    has: list[Condition] = Field(default=[], max_length=10)
    without: list[Condition] = Field(default=[], max_length=10)
    by: str | None = Field(default=None, description=f"Optional breakdown: {', '.join(BREAKDOWNS)}")


class CountResponse(BaseModel):
    refused: bool
    count: int | None
    groups: dict[str, int | None]
    message: str


def create_app(folder: Path, private: Path | None = None) -> FastAPI:
    app = FastAPI(title="Mini Clinical Data Platform", description="Counts of patients. Small counts are refused.")

    @app.post("/count")
    def count(request: CountRequest) -> CountResponse:
        """Count patients who meet every condition in `has` and none in `without`."""
        try:
            answer = ask(folder, Question(tuple(request.has), tuple(request.without), request.by), private)
        except QuestionError as error:
            raise HTTPException(422, str(error)) from error
        return CountResponse(refused=answer.count is None, count=answer.count, groups=answer.groups, message=answer.text)

    @app.get("/codes")
    def codes(search: Annotated[str, Query(min_length=2, max_length=60)]) -> list[dict[str, Any]]:
        """Look up the code of a diagnosis, drug or lab test."""
        return [{"kind": kind, "code": code, "description": text} for kind, code, text in find_codes(folder, search)]

    return app
