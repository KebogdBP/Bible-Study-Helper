"""Validation and history for generated discussion questions."""

from difflib import SequenceMatcher
import json
import re
import unicodedata

from .ai import ServiceError

QUESTION_COUNT = 5
QUESTION_MODES = {
    "questions-observation": ("🔎", "Наблюдение"),
    "questions-interpretation": ("💡", "Толкование"),
    "questions-application": ("🌱", "Применение"),
}
QUESTION_METHODS = {
    "observation": (
        "Помоги группе увидеть, что сказано в тексте. Выбирай только уместные для отрывка приёмы: "
        "кто, что, где, когда и как; явная причина, если её называет автор; повторы и ключевые слова; "
        "перечни, акценты, последовательность, сходства, контрасты и связки между фразами. "
        "Ответы должны быть проверяемы при чтении отрывка без справочника. Если спрашиваешь о связи, "
        "проследи её по формулировкам автора. Оставь объяснение смысла и жизненные выводы другим этапам."
    ),
    "interpretation": (
        "Помоги группе понять, что автор сообщает первоначальным адресатам. Начинай с увиденной детали "
        "и спрашивай о её смысле, функции или вкладе в ход мысли. Учитывай содержание, ближайший контекст, "
        "замысел книги, жанр и историческую обстановку. Сопоставляй с проверенными параллелями, "
        "переводами и оригиналом там, где это проясняет смысл. В подсказках покажи текстовое основание; "
        "при существенной неоднозначности предложи сравнить обоснованные прочтения. Не переходи к жизненным советам."
    ),
    "application": (
        "Помоги группе откликнуться на смысл текста. Свяжи каждый вопрос с конкретным принципом отрывка "
        "и уместной ситуацией сегодня. Учитывай разницу между исходной обстановкой и нашей; особые "
        "поручения первоначальным адресатам не превращай в универсальные обязанности. Предлагай "
        "уместные варианты: что принять всерьёз, где нужна перемена, какое решение или действие "
        "возможно и как воплотить его на этой неделе. В подсказке покажи возможный отклик, "
        "оставляя участникам выбор и возможность не раскрывать личное."
    ),
}


def is_question_mode(mode):
    return mode == "questions" or mode in QUESTION_MODES


def normalized(question):
    text = unicodedata.normalize("NFKC",question).casefold().replace("ё","е")
    return " ".join(re.findall(r"[^\W_]+",text))


def similar(first, second):
    a,b = normalized(first),normalized(second)
    if a == b:
        return True
    if not a or not b:
        return False
    words_a,words_b = set(a.split()),set(b.split())
    overlap = len(words_a & words_b) / len(words_a | words_b)
    return overlap >= .82 or SequenceMatcher(None,a,b).ratio() >= .88


def recover_previous(text):
    """Previous versions stored the visible batch as plain text."""
    questions = []
    for line in text.splitlines():
        match = re.match(r"^\s*\d+[.)]\s*(.*\?)",line.replace("**",""))
        if match:
            questions.append(match[1].strip())
    return questions


def candidate_questions(raw):
    try:
        items = json.loads(raw)["questions"]
        if not isinstance(items,list):
            return []
        return [item["question"].strip() for item in items
                if isinstance(item,dict) and isinstance(item.get("question"),str)][:10]
    except (ValueError,TypeError,KeyError):
        return []


def validated_batch(raw, previous):
    try:
        items = json.loads(raw)["questions"]
        if not isinstance(items,list) or len(items) != QUESTION_COUNT:
            return []
        batch = []
        for item in items:
            question,answer = item["question"].strip(),item["answer"].strip()
            if (not question.endswith("?") or question.count("?") != 1 or "\n" in question
                    or not 8 <= len(question) <= 360 or not 3 <= len(answer) <= 700
                    or answer.casefold().startswith("ответ для руководителя")
                    or any(similar(question, old) for old in previous)
                    or any(similar(question, old) for old,_ in batch)):
                return []
            batch.append((question,answer))
        return batch
    except (ValueError,TypeError,KeyError,AttributeError):
        return []


async def generate_batch(ai, data, previous):
    rejected = []
    for _ in range(3):
        raw = await ai.complete("questions", {
            **data,"previous_questions":previous,"rejected_questions":rejected,
        },want_json=True)
        batch = validated_batch(raw,previous)
        if batch:
            questions = [question for question,_ in batch]
            text = "\n\n".join(f"{i}. {question}\nОтвет для руководителя: {answer}"
                               for i,(question,answer) in enumerate(batch,1))
            return questions,text
        # A retry may still use good ideas from an incomplete batch. Only forbid actual duplicates.
        for question in candidate_questions(raw):
            if any(similar(question, old) for old in previous) and question not in rejected:
                rejected.append(question)
    raise ServiceError("The model could not produce five distinct questions")
