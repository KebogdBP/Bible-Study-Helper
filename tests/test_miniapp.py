import asyncio
from copy import deepcopy
from dataclasses import asdict
import hashlib
import hmac
import json
from pathlib import Path
import time
import unittest
from urllib.parse import parse_qs, urlencode, urlsplit

from aiohttp.test_utils import TestClient, TestServer

from study.bot import Bot, MODES, Session, Store, keyboard
from study.corpus import Corpus
from study.miniapp import create_app, revision, telegram_user
from study.reference import Passage

TOKEN = "fixture-token"
DB = Path("data/bible.sqlite")


def signed(user, date=None):
    fields = {"user":json.dumps({"id":user}),"auth_date":str(date or int(time.time())),
              "query_id":"fixture-query","signature":"fixture-signature"}
    message = "\n".join(f"{key}={value}" for key,value in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData",TOKEN.encode(),"sha256")
    fields["hash"] = hmac.new(secret,message.encode(),hashlib.sha256).hexdigest()
    return urlencode(fields)


class WebAppIdentity(unittest.TestCase):
    def test_signed_user_and_invalid_data(self):
        genuine = signed(12345)
        self.assertEqual(telegram_user(genuine,TOKEN),12345)
        self.assertIsNone(telegram_user(genuine,"other-token"))
        self.assertIsNone(telegram_user(genuine.replace("12345","54321"),TOKEN))
        self.assertIsNone(telegram_user(genuine+"&auth_date=0",TOKEN))
        self.assertIsNone(telegram_user(signed(12345,int(time.time()) - 86400),TOKEN))

    def test_chat_links_the_selected_passage(self):
        buttons = keyboard("passage-a","https://study.invalid/")["inline_keyboard"]
        self.assertEqual(buttons[0][0]["web_app"]["url"],"https://study.invalid/?passage=passage-a")
        callbacks = [button["callback_data"] for row in buttons for button in row if "callback_data" in button]
        self.assertEqual(callbacks,[f"s:passage-a:{mode}" for mode in MODES])
        self.assertEqual(buttons[-1][0]["text"],"📅 1/7")


class FakeTelegram:
    def __init__(self):
        self.sent = []
        self.acknowledgements = []
        self.documents = []

    async def send(self,chat_id,text,keyboard=None):
        self.sent.append((chat_id,text,keyboard))

    async def answer(self,callback_id,text=None):
        self.acknowledgements.append((callback_id,text))

    async def typing(self,chat_id):
        pass

    async def send_study_documents(self, chat_id, title, markdown, pdf):
        self.documents.append((chat_id,title,markdown,pdf))


class FakeAI:
    def __init__(self):
        self.calls = []
        self.transcriptions = []
        self.ready = asyncio.Event()

    async def transcribe(self,audio,filename,mime):
        self.transcriptions.append((audio,filename,mime))
        return "" if audio == b"silence" else "Что значит держаться истинного слова?"

    async def complete(self,prompt,data,**kwargs):
        self.calls.append((prompt,deepcopy(data)))
        if prompt == "analysis":
            return "Проверенный общий анализ"
        await self.ready.wait()
        if prompt == "questions":
            topics = ("порядок событий","поступок рыбака","слова Иисуса","роль других учеников","обстановка беседы",
                      "забота о ближнем","реакция Петра","развитие разговора","образ пастуха","приглашение следовать",
                      "тон беседы","обстановка на берегу","роль повторения","ответственность перед общиной","связь слов с действиями",
                      "отклик собеседника","готовность к служению","обращение по имени","толкование образа","взаимное доверие",
                      "следующий поступок","забота о новичках","приоритеты наставника","роль молчания","действия на неделе")
            offset = len(data["previous_questions"])
            return json.dumps({"questions":[{"question":f"Что показывает {topic}?", "answer":"Подсказка руководителю."}
                                            for topic in topics[offset:offset+5]]})
        if prompt == "dialog":
            return f"Ответ на вопрос: {data['question']}"
        if prompt == "weekly-practice":
            truth_and_practice = (
                ("Любовь проявляется в заботе.","В эту неделю я один раз помогу соседу."),
                ("Христос доверяет людям служение.","До пятницы я возьму одну небольшую задачу для группы."),
                ("Иисус обращается к человеку лично.","Семь дней подряд я буду молиться за одного человека по имени."),
                ("Восстановление возможно после ошибки.","В субботу я запишу один будущий шаг после недавней неудачи."),
                ("Наставление требует терпения.","За семь дней я трижды предложу новичку помощь."),
            )
            options = [{"truth":truth,"reference":data["passage_text"][0]["ref"],"practice":practice,
                        "check":"Отмечу выполнение."} for truth,practice in truth_and_practice]
            if not data["format_retry"]:
                options[-1]["reference"] = "Ин. 22:1"
            return json.dumps({"options":options})
        return f"Материал {prompt} для {data['title']}"


@unittest.skipUnless(DB.is_file(),"Build the Bible corpus first.")
class MiniAppAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ai = FakeAI()
        self.corpus = Corpus(DB)
        self.store = Store(":memory:")
        self.bot = Bot(FakeTelegram(),self.ai,self.corpus,self.store)
        self.passage = Session("study-a",asdict(Passage("John",21,15,21,17)),notes="Новые участники")
        self.store.save(123,self.passage)
        self.client = TestClient(TestServer(create_app(self.bot,TOKEN)))
        await self.client.start_server()
        self.headers = {"X-Telegram-Init-Data":signed(123)}

    async def asyncTearDown(self):
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs,return_exceptions=True)
        await self.client.close()
        self.store.db.close()
        self.corpus.db.close()

    async def test_study_is_accessible_only_to_signed_owner(self):
        self.assertEqual((await self.client.get("/api/study")).status,401)
        foreign = await self.client.get("/api/study?passage=study-a",headers={"X-Telegram-Init-Data":signed(555)})
        self.assertIsNone((await foreign.json())["passage"])
        stale = await self.client.get("/api/study?passage=old",headers=self.headers)
        self.assertEqual(stale.status,409)
        response = await self.client.get("/api/study?passage=study-a",headers=self.headers)
        body = await response.json()
        self.assertEqual(body["passage"]["title"],"Иоанн 21:15–17")
        self.assertEqual(body["passage"]["notes"],"Новые участники")
        self.assertTrue(body["passage"]["preview"])

    async def test_export_prepares_missing_sections_and_sends_both_files_once(self):
        self.passage.materials["intro"] = "Заранее сохранённое введение."
        self.store.save(123,self.passage)
        params = {"passage":"study-a","revision":revision(self.passage),
                  "id":"f693daa2-0ae9-4860-8ae4-3c709f89efd5","chat_id":"999"}
        self.assertEqual((await self.client.post("/api/export",params=params)).status,401)
        self.assertEqual((await self.client.get("/api/export",params=params,headers=self.headers)).status,404)
        for _ in range(2):
            self.assertEqual((await self.client.post("/api/export",params=params,headers=self.headers)).status,202)
        self.ai.ready.set()
        self.assertTrue(await self.bot.export_tasks[(123,"study-a",self.passage.notes)])
        for request in (self.client.get,self.client.post):
            response = await request("/api/export",params=params,headers=self.headers)
            self.assertEqual(await response.json(),{"sent":True})
        [(chat_id,title,markdown,pdf)] = self.bot.telegram.documents
        self.assertEqual((chat_id,title),(123,"Иоанн 21:15–17"))
        text = markdown.decode()
        self.assertIn("21:17 ",text)
        self.assertIn("Заранее сохранённое введение.",text)
        self.assertNotIn("Новые участники",text)
        for heading in ("Текст отрывка","Контекст","Введение","Направление группы","Интерактив","1/7",
                        "Вопросы · Наблюдение","Вопросы · Толкование","Вопросы · Применение"):
            self.assertIn(f"## {heading}\n",text)
        self.assertEqual(text.count("Ответ для руководителя:"),15)
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertNotIn("intro",[mode for mode,_ in self.ai.calls])

    async def test_export_discards_an_in_progress_snapshot_after_note_change(self):
        params = {"passage":"study-a","revision":revision(self.passage),
                  "id":"f693daa2-0ae9-4860-8ae4-3c709f89efd5"}
        response = await self.client.post("/api/export",params=params,headers=self.headers)
        self.assertEqual(response.status,202)
        task = self.bot.export_tasks[(123,"study-a",self.passage.notes)]
        current = self.store.get(123)
        self.bot.append_notes(current,"Новая заметка")
        self.store.save(123,current)
        self.ai.ready.set()
        self.assertFalse(await task)
        response = await self.client.get("/api/export",params=params,headers=self.headers)
        self.assertEqual(response.status,409)
        self.assertEqual(self.bot.telegram.documents,[])

    async def test_passage_tabs_share_analysis_and_keep_results(self):
        query = urlencode({"passage":"study-a","revision":revision(self.passage)})
        pending = []
        for mode in MODES:
            target = f"/api/material/{mode}?{query}"
            self.assertEqual((await self.client.post(target,headers=self.headers)).status,202)
            self.assertEqual((await self.client.post(target,headers=self.headers)).status,202)
            pending.append(target)
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs)
        for target in pending:
            response = await self.client.get(target,headers=self.headers)
            result = await response.json()
            if "/questions?" in target:
                self.assertEqual(result["text"].count("Ответ для руководителя:"),5)
                self.assertEqual(result["question_batch"],1)
            elif "/weekly-practice?" in target:
                self.assertTrue(result["text"].startswith("Выберите вместе одну истину"))
                self.assertEqual(result["text"].count("Практика:"),5)
                self.assertEqual(result["text"].count("Как проверить:"),5)
                self.assertEqual(result["text"].count("(Иоанн 21:15)"),5)
                self.assertNotIn("22:1",result["text"])
            else:
                self.assertIn("Иоанн 21:15–17",result["text"])
        self.assertEqual([key for key,data in self.ai.calls].count("analysis"),1)
        weekly_requests = [data for mode,data in self.ai.calls if mode == "weekly-practice"]
        self.assertEqual([data["format_retry"] for data in weekly_requests],[False,True])
        self.assertEqual(weekly_requests[0]["leader_notes"],"Новые участники")
        self.assertEqual(len(weekly_requests[0]["passage_text"]),3)
        self.assertEqual(len(self.ai.calls),len(MODES)+2)
        self.assertEqual(set(self.store.get(123).materials),set(MODES))
        updated = self.store.get(123)
        self.bot.append_notes(updated,"30 минут на встречу")
        self.store.save(123,updated)
        old = await self.client.get(pending[0],headers=self.headers)
        self.assertEqual(old.status,409)
        self.assertEqual((await old.json())["changed"],"notes")
        self.assertFalse(self.store.get(123).materials)

    async def test_unrecognized_quote_keeps_the_current_study_until_reference_arrives(self):
        quote = "«Так в другой редакции напечатан этот библейский отрывок»"
        await self.bot.handle_text(123,123,quote + "\nЗаметки: Встреча на полчаса")
        old = self.store.get(123)
        self.assertEqual(old.excerpt,"")
        self.assertEqual(old.notes,"Новые участники")
        self.assertEqual(old.pending_excerpt,quote)
        await self.bot.handle_text(123,123,"Рим. 8:28")
        self.assertNotEqual(self.store.get(123).study_id,old.study_id)
        self.assertEqual(self.store.get(123).excerpt,quote)
        self.assertEqual(self.store.get(123).notes,"Встреча на полчаса")

    async def test_questions_rounds_share_history_and_reposted_cursor(self):
        params = {"passage":"study-a","revision":revision(self.passage)}
        self.ai.ready.set()
        self.assertEqual((await self.client.post("/api/material/questions",params=params,headers=self.headers)).status,202)
        await asyncio.gather(*self.bot.jobs)
        params["after"] = "1"
        self.ai.ready.clear()
        for _ in range(2):
            self.assertEqual((await self.client.post("/api/material/questions",params=params,headers=self.headers)).status,202)
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs)
        response = await self.client.post("/api/material/questions",params=params,headers=self.headers)
        self.assertEqual((await response.json())["question_batch"],2)
        session = self.store.get(123)
        self.assertEqual(len(set(session.question_history)),10)
        question_calls = [data for mode,data in self.ai.calls if mode == "questions"]
        self.assertEqual(question_calls[1]["previous_questions"],session.question_history[:5])

    async def test_question_kinds_share_analysis_and_keep_separate_batches(self):
        kinds = ("observation", "interpretation", "application")
        paths = {kind: f"/api/material/questions-{kind}" for kind in kinds}
        params = {"passage": "study-a", "revision": revision(self.passage)}

        responses = await asyncio.gather(*(
            self.client.post(path, params=params, headers=self.headers) for path in paths.values()
        ))
        for response in responses:
            self.assertEqual(response.status, 202)
            await response.json()
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs)

        first_batches = {}
        for kind, path in paths.items():
            response = await self.client.get(path, params=params, headers=self.headers)
            self.assertEqual(response.status, 200)
            batch = await response.json()
            self.assertEqual(batch["question_batch"], 1)
            self.assertEqual(batch["text"].count("Ответ для руководителя:"), 5)
            first_batches[kind] = batch
        self.assertEqual(len({batch["text"] for batch in first_batches.values()}), 3)
        initial_calls = [data for prompt, data in self.ai.calls if prompt == "questions"]
        self.assertEqual({data["question_kind"] for data in initial_calls}, set(kinds))
        self.assertTrue(all(data["question_method"].strip() for data in initial_calls))
        self.assertEqual(len({data["question_method"] for data in initial_calls}), 3)
        self.assertTrue(all(data["leader_notes"] == "Новые участники" for data in initial_calls))

        observation_cursor = {**params, "after": "1"}
        self.ai.ready.clear()
        for _ in range(2):
            response = await self.client.post(paths["observation"], params=observation_cursor, headers=self.headers)
            self.assertEqual(response.status, 202)
            await response.json()
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs)
        response = await self.client.post(paths["observation"], params=observation_cursor, headers=self.headers)
        self.assertEqual(response.status, 200)
        new_observation = await response.json()
        self.assertEqual(new_observation["question_batch"], 2)
        self.assertNotEqual(new_observation["text"], first_batches["observation"]["text"])

        response = await self.client.get("/api/study", headers=self.headers)
        current = await response.json()
        for kind, first_batch in first_batches.items():
            expected = new_observation if kind == "observation" else first_batch
            mode = f"questions-{kind}"
            self.assertEqual(current["question_batches"][mode], expected["question_batch"])
            self.assertEqual(current["materials"][mode], expected["text"])
        model_calls = [data for prompt, data in self.ai.calls if prompt == "questions"]
        session = self.store.get(123)
        self.assertEqual(len(model_calls), len(initial_calls) + 1)
        self.assertEqual(len(set(session.question_history)), 20)
        self.assertEqual(model_calls[-1]["previous_questions"], session.question_history[:15])
        self.assertEqual(sum(prompt == "analysis" for prompt, _ in self.ai.calls), 1)

    async def test_question_kind_uses_legacy_history_and_refreshes_for_new_notes(self):
        legacy = "Что говорит автор о прошлом?"
        self.passage.materials["questions"] = f"1. {legacy}\nОтвет для руководителя: Сверьтесь с текстом."
        self.store.save(123, self.passage)
        path = "/api/material/questions-application"
        params = {"passage": "study-a", "revision": revision(self.passage)}
        self.ai.ready.set()
        response = await self.client.post(path, params=params, headers=self.headers)
        self.assertEqual(response.status, 202)
        await response.json()
        await asyncio.gather(*self.bot.jobs)
        first = await (await self.client.get(path, params=params, headers=self.headers)).json()
        self.assertEqual(first["question_batch"], 1)
        self.assertEqual(self.ai.calls[-1][1]["previous_questions"], [legacy])

        await self.bot.save_notes(123, 123, "Половина группы читает текст впервые")
        updated = self.store.get(123)
        response = await self.client.get(path, params=params, headers=self.headers)
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["changed"], "notes")
        params["revision"] = revision(updated)
        response = await self.client.post(path, params=params, headers=self.headers)
        self.assertEqual(response.status, 202)
        await response.json()
        await asyncio.gather(*self.bot.jobs)
        updated_batch = await (await self.client.get(path, params=params, headers=self.headers)).json()
        self.assertNotEqual(updated_batch["text"], first["text"])
        self.assertEqual(updated_batch["text"].count("Ответ для руководителя:"), 5)
        last_payload = self.ai.calls[-1][1]
        self.assertIn("Половина группы читает текст впервые", last_payload["leader_notes"])
        self.assertEqual(last_payload["previous_questions"], updated.question_history)

        await self.bot.handle_text(123, 123, "Рим. 8:28")
        await asyncio.gather(*self.bot.jobs)
        next_passage = await (await self.client.get("/api/study", headers=self.headers)).json()
        self.assertNotEqual(next_passage["passage"]["id"], params["passage"])
        self.assertNotIn("questions-application", next_passage["materials"])
        self.assertEqual(next_passage["question_batches"].get("questions-application", 0), 0)
        self.assertEqual(self.store.get(123).question_history, [])

    async def test_unknown_question_kind_does_not_start_generation(self):
        params = {"passage": "study-a", "revision": revision(self.passage)}
        response = await self.client.post("/api/material/questions-unknown", params=params, headers=self.headers)
        self.assertEqual(response.status, 404)
        self.assertEqual(self.ai.calls, [])

    async def test_chat_questions_menu_generates_only_the_chosen_stage(self):
        self.bot.web_url = "https://study.invalid/"
        telegram = self.bot.telegram

        async def click(query_id, callback_data):
            await self.bot.callback({"id": query_id, "data": callback_data, "from": {"id": 123},
                                     "message": {"chat": {"id": 123, "type": "private"}}})

        await click("open-stage-menu", "s:study-a:questions")
        self.assertEqual(self.ai.calls, [])
        buttons = [button for row in telegram.sent[-1][2]["inline_keyboard"] for button in row]
        stages = {button["callback_data"].rsplit(":", 1)[-1]: button for button in buttons if "callback_data" in button}
        self.assertEqual(set(stages), {"questions-observation", "questions-interpretation", "questions-application"})

        chosen = stages["questions-interpretation"]["callback_data"]
        self.ai.ready.set()
        await click("choose-interpretation", chosen)
        await asyncio.gather(*self.bot.jobs)
        _, first, markup = telegram.sent[-1]
        self.assertIn("Толкование", first.splitlines()[0])
        self.assertEqual(first.count("Ответ для руководителя:"), 5)
        buttons = [button for row in markup["inline_keyboard"] for button in row]
        refresh = next(button for button in buttons if button["text"] == "Ещё 5 вопросов")
        self.assertEqual(refresh["callback_data"], chosen)
        web_url = next(button["web_app"]["url"] for button in buttons if "web_app" in button)
        self.assertEqual(parse_qs(urlsplit(web_url).query),
                         {"passage": ["study-a"], "tab": ["questions"], "kind": ["questions-interpretation"]})

        await click("refresh-interpretation", refresh["callback_data"])
        await asyncio.gather(*self.bot.jobs)
        self.assertNotEqual(telegram.sent[-1][1], first)
        self.assertEqual(telegram.sent[-1][1].count("Ответ для руководителя:"), 5)
        self.assertEqual([query_id for query_id, _ in telegram.acknowledgements],
                         ["open-stage-menu", "choose-interpretation", "refresh-interpretation"])
        self.assertEqual([data["question_kind"] for prompt, data in self.ai.calls if prompt == "questions"],
                         ["interpretation", "interpretation"])

    async def test_dialog_works_without_passage_and_shares_ordered_history(self):
        self.ai.ready.set()
        headers = {"X-Telegram-Init-Data":signed(555)}
        study = await (await self.client.get("/api/study",headers=headers)).json()
        params = {"revision":study["dialog_revision"]}
        for id,question in [("dialog-fixture-1","Почему листья меняют цвет?"),
                            ("dialog-fixture-2","Объясни проще")]:
            payload = {"id":id,"question":question}
            response = await self.client.post("/api/dialog",params=params,json=payload,headers=headers)
            self.assertEqual(response.status,202)
            await asyncio.gather(*self.bot.jobs)
            response = await self.client.post("/api/dialog",params=params,json=payload,headers=headers)
            self.assertEqual((await response.json())["turn"]["question"],question)
        calls = [data for mode,data in self.ai.calls if mode == "dialog"]
        self.assertEqual(calls[1]["history"][0]["question"],"Почему листья меняют цвет?")
        self.assertNotIn("current_passage",calls[0])
        params = {"revision":self.passage.dialog_revision}
        response = await self.client.get("/api/dialog",params=params,headers=self.headers)
        self.assertEqual((await response.json())["turns"],[])

    async def test_dialog_resets_for_first_passage_and_keeps_same_passage_history(self):
        user = 555
        headers = {"X-Telegram-Init-Data":signed(user)}
        turn = {"id":"previous-question","question":"Кого обсуждаем?","answer":"Речь о Титу."}
        self.store.save_dialog(user,[turn])
        initial = self.store.get(user).dialog_revision
        await self.bot.handle_text(user,user,"Ин. 21:15–17")
        study = self.store.get(user)
        self.assertNotEqual(study.dialog_revision,initial)
        self.assertEqual(self.store.dialog(user),[])

        self.store.save_dialog(user,[turn])
        await self.bot.handle_text(user,user,"Ин. 21:15–17\nЗаметки: Встреча на полчаса")
        notes = self.store.get(user)
        self.assertEqual(notes.dialog_revision,study.dialog_revision)
        self.assertEqual(self.store.dialog(user),[turn])
        passage = Passage(**notes.passage)
        await self.bot.set_passage(user,user,notes,passage,excerpt="Короткая цитата")
        updated = self.store.get(user)
        self.assertEqual(updated.dialog_revision,study.dialog_revision)
        response = await self.client.get("/api/dialog",params={"revision":study.dialog_revision},headers=headers)
        self.assertEqual((await response.json())["turns"],[turn])

        await self.bot.handle_text(user,user,"Рим. 8:28")
        current = self.store.get(user)
        self.assertNotEqual(current.dialog_revision,study.dialog_revision)
        self.assertEqual(self.store.dialog(user),[])
        stale = {"revision":study.dialog_revision}
        question = {"id":"stale-question","question":"Вопрос с открытой старой вкладки"}
        responses = [
            await self.client.get("/api/dialog",params=stale,headers=headers),
            await self.client.post("/api/dialog",params=stale,json=question,headers=headers),
            await self.client.post("/api/dialog/voice",params={**stale,"id":"stale-recording"},
                                   data=b"old voice",headers={**headers,"Content-Type":"audio/ogg"}),
        ]
        for response in responses:
            self.assertEqual(response.status,409)
            self.assertEqual((await response.json())["changed"],"dialog")
        self.assertNotIn(user,self.bot.dialog_tasks)
        self.assertEqual((await self.client.get("/api/study",params={"passage":updated.study_id},
                                                headers=headers)).status,409)

    async def test_new_without_passage_discards_pending_dialog_and_clears_retry(self):
        user = 555
        before = self.store.get(user).dialog_revision
        started = asyncio.Event()
        release = asyncio.Event()

        async def late_answer(prompt,data,**kwargs):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return "Ответ от предыдущего диалога"

        self.ai.complete = late_answer
        await self.bot.ask_in_chat(user,user,"Вопрос перед сбросом")
        await started.wait()
        self.bot.dialog_voice_until[user] = time.monotonic() + 600
        await self.bot.message({"chat":{"id":user,"type":"private"},"from":{"id":user},"text":"/new"})
        release.set()
        await asyncio.gather(*self.bot.jobs,return_exceptions=True)
        self.assertNotIn(user,self.bot.dialog_voice_until)
        self.assertNotIn(user,self.bot.dialog_tasks)
        self.assertEqual(self.store.dialog(user),[])
        self.assertEqual(len(self.bot.telegram.sent),1)
        after = self.store.get(user)
        self.assertIsNone(after.passage)
        self.assertNotEqual(after.dialog_revision,before)
        headers = {"X-Telegram-Init-Data":signed(user)}
        response = await self.client.get("/api/dialog",params={"revision":before},headers=headers)
        self.assertEqual(response.status,409)
        response = await self.client.get("/api/dialog",params={"revision":after.dialog_revision},headers=headers)
        self.assertEqual(await response.json(),{"turns":[]})

    async def test_legacy_questions_keep_history_but_regenerate_invalid_batch(self):
        self.passage.materials["questions"] = "\n".join(f"{i}. Иной вопрос из архива {i}?\nОтвет для руководителя: Текст."
                                                          for i in range(1,5))
        self.store.save(123,self.passage)
        response = await self.client.get("/api/study",headers=self.headers)
        result = await response.json()
        self.assertNotIn("questions",result["materials"])
        params = {"passage":"study-a","revision":revision(self.passage)}
        self.ai.ready.set()
        self.assertEqual((await self.client.post("/api/material/questions",params=params,headers=self.headers)).status,202)
        await asyncio.gather(*self.bot.jobs)
        self.assertEqual(len(self.store.get(123).question_history),9)

    async def test_short_titus_excerpt_contains_every_full_verse(self):
        passage = Passage("Titus",1,7,1,9)
        self.store.save(123,Session("titus-range",asdict(passage)))
        response = await self.client.get("/api/study",headers=self.headers)
        shown = (await response.json())["passage"]
        studied = self.corpus.packet(passage)["passage"]
        self.assertEqual(shown["title"],"Титу 1:7–9")
        self.assertEqual(shown["verse_count"],3)
        self.assertEqual([verse["verse"] for verse in shown["preview"]],[7,8,9])
        self.assertEqual([verse["text"] for verse in shown["preview"]],[verse["text"] for verse in studied])
        self.assertIn("держащийся истинного слова",shown["preview"][-1]["text"].lower())

    async def test_voice_input_transcribes_once_and_stays_in_dialog(self):
        self.store.save_dialog(123,[{"id":"previous-voice-case","question":"Кого обсуждаем?","answer":"Речь о Титу."}])
        headers = {**self.headers,"Content-Type":"audio/mp4"}
        params = {"id":"voice-fixture-01","revision":self.passage.dialog_revision}
        for _ in range(2):
            response = await self.client.post("/api/dialog/voice",params=params,headers=headers,data=b"voice bytes")
            self.assertEqual(response.status,202)
            self.assertTrue((await response.json())["pending"]["voice"])
        self.ai.ready.set()
        await asyncio.gather(*self.bot.jobs)
        response = await self.client.get("/api/dialog",params=params,headers=self.headers)
        turn = (await response.json())["turn"]
        self.assertEqual(turn["question"],"Что значит держаться истинного слова?")
        self.assertTrue(turn["voice"])
        self.assertEqual(self.ai.transcriptions,[(b"voice bytes","question.m4a","audio/mp4")])
        self.assertEqual(self.ai.calls[-1][0],"dialog")
        self.assertEqual(self.ai.calls[-1][1]["history"][0]["id"],"previous-voice-case")

    async def test_voice_rejects_bad_formats_and_does_not_save_silence(self):
        params = {"id":"voice-fixture-02","revision":self.passage.dialog_revision}
        response = await self.client.post("/api/dialog/voice",params=params,
            headers={**self.headers,"Content-Type":"text/plain"},data=b"test")
        self.assertEqual(response.status,415)
        response = await self.client.post("/api/dialog/voice",params=params,
            headers={**self.headers,"Content-Type":"audio/webm;codecs=opus"},data=b"silence")
        self.assertEqual(response.status,202)
        await asyncio.gather(*self.bot.jobs,return_exceptions=True)
        self.assertEqual(self.store.dialog(123),[])
        response = await self.client.get("/api/dialog",params=params,headers=self.headers)
        self.assertEqual(response.status,503)
