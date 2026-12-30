"""What the tools take in common: the window, whose view it is and the filters, as inputs with their descriptions.
figures/inputs.py reads them into the Filters of the figures."""
from typing import Annotated, Literal

from pydantic import Field

import config
from figures.inputs import MAX_WEEKS

Weeks = Annotated[int, Field(ge=1, le=MAX_WEEKS, description="window length in weeks")]
End = Annotated[str | None, Field(description="ISO date: the window ends with its week. Default: the latest collection")]
Provider = Annotated[str | None, Field(description="data source; default: the main one")]
Perspective = Annotated[str | None, Field(description="one of our brands, read as 'us'; or 'Our brands' for all as one. "
                                                      "Default: the project's")]
Engines = Annotated[list[str] | None, Field(description=f"keep these engines, of {', '.join(config.ENGINES)}")]
Groups = Annotated[list[str] | None, Field(description="keep these prompt groups (codes)")]
Prompts = Annotated[list[int] | None, Field(description="keep these prompts (numbers)")]
Branded = Annotated[Literal["non-branded", "branded", "both"], Field(
    description="answers to prompts that don't name us (default), or to those that do. Two different figures: ask for each, "
                "never pool or compare them. both: for ai_answer_rate only")]
BrandedList = Annotated[Literal["non-branded", "branded", "both"], Field(
    description="answers to prompts that don't name us, to those that do, or both (default)")]
WhoseBrand = Annotated[list[str] | None, Field(description="visibility, first_mention, share_of_voice: whose figure. "
                                                           "Otherwise: only answers naming one of these brands")]
Brand = Annotated[list[str] | None, Field(description="only answers naming one of these brands")]
Site = Annotated[list[str] | None, Field(description="only answers citing one of these sites, e.g. reddit.com")]
Page = Annotated[list[int] | None, Field(description="only answers citing one of these pages (ids)")]
Fields = Annotated[list[str] | None, Field(
    description="only answers where an analysis found this, written <analysis>.<field>=<value>, or "
                "<analysis>.<field>.<item>=<value> for a stance. Of one field any value, of different fields all")]
Limit = Annotated[int, Field(ge=1, le=500, description="rows to return")]
FromRow = Annotated[int, Field(ge=0, description="skip this many rows (next_from of the last reply)")]
FromChar = Annotated[int, Field(ge=0, description="start here (next_from_char of the last reply)")]
MaxChars = Annotated[int, Field(ge=100, le=12_000, description="characters of the text to return")]
