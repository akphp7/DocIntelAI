"""List the filings the assistant can answer from."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.auth.dependencies import CurrentUser, get_current_user
from app.database.library import FilingStatus, load_library

router = APIRouter(tags=["library"])


class FilingResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, from_attributes=True)

    id: UUID
    ticker: str
    company_name: str = Field(serialization_alias="companyName")
    form: str
    fiscal_year: int = Field(serialization_alias="fiscalYear")
    filing_date: date = Field(serialization_alias="filingDate")
    source_url: str = Field(serialization_alias="sourceUrl")
    status: FilingStatus


class LibraryResponse(BaseModel):
    filings: list[FilingResponse]


@router.get("/library")
async def get_library(_user: CurrentUser = Depends(get_current_user)) -> LibraryResponse:
    filings = await run_in_threadpool(load_library)
    return LibraryResponse(filings=[FilingResponse.model_validate(f) for f in filings])
