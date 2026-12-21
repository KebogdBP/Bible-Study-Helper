"""Generate and validate five passage-based practices for one week."""

import json

from .ai import ServiceError
from .questions import similar
from .reference import BOOKS


def validated_options(raw, references):
    try:
        options = json.loads(raw)["options"]
        if not isinstance(options,list) or len(options) != 5:
            return []
        result = []
        for option in options:
            truth,reference,practice,check = (option[key].strip()
                                              for key in ("truth","reference","practice","check"))
            if (reference not in references
                    or any(not field or len(field) > limit or len(field.splitlines()) != 1
                           for field,limit in ((truth,220),(practice,300),(check,160)))
                    or any(similar(truth,previous[0]) or similar(practice,previous[2]) for previous in result)):
                return []
            result.append((truth,reference,practice,check))
        return result
    except (ValueError,TypeError,KeyError,AttributeError):
        return []


async def generate_weekly_practices(ai, data):
    references = {verse["ref"] for verse in data["passage_text"]}
    for attempt in range(2):
        raw = await ai.complete("weekly-practice", {
            **data,"format_retry":bool(attempt),
        },want_json=True)
        options = validated_options(raw,references)
        if options:
            instruction = ("Выберите вместе одну истину и практикуйте её семь дней. "
                           "На следующей встрече обсудите, что получилось.")
            cards = []
            for index,(truth,reference,practice,check) in enumerate(options,1):
                book,coordinates = reference.split(" ",1)
                cards.append(f"{index}. {truth} ({BOOKS[book]} {coordinates})\n"
                             f"Практика: {practice}\nКак проверить: {check}")
            return "\n\n".join([instruction,*cards])
    raise ServiceError("The model could not produce five distinct weekly practices")
