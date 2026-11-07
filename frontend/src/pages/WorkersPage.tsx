import { useEffect, useState } from "react";
import { Download, KeyRound, Trash2, UserPlus, UserRound } from "lucide-react";
import { api, AuthError, type ConsentSubject, type ConsentType, type Worker } from "../api";
import { NAME_REVIEW_NOTICE, ONE_CHAR_PART_MESSAGE, nameCoreLength, oneCharHangulPart } from "../names";
import { ACCESS_CODE_UNKNOWN_HINT, accessCodeText } from "../workerCodes";

// 직접 정하는 코드는 4~12자리 숫자만 받는다(서버와 같은 규칙). 비우면 서버가 6자리를 만든다.
const CODE_RE = /^\d{4,12}$/;
// 예전에 만든 짧은 코드. 로그인은 되지만 대입으로 뚫리기 쉬워 새로 만들기를 권한다.
// 서버가 전체 코드를 모르는 예전 근로자도 있으므로 길이 필드로 판단한다.
const isWeakCode = (w: Worker) => w.access_code_length < 6;

// 내보낸 JSON을 파일로 저장한다. 서버는 사본을 남기지 않으므로 이 파일이 사업주가 가진 유일한 사본이다.
// 파일 이름에 근로자 이름을 넣지 않는다(다운로드 폴더·브라우저 기록에 남는다).
function downloadJson(filename: string, data: unknown) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

const SUBJECT_LABEL: Record<ConsentSubject, string> = { self: "당사자", guardian: "보호자" };

// 동의 종류별 화면 문구와 목록 응답의 상태 필드. 개인정보 처리방침(docs/privacy)의 두 항목과 맞춘다.
// 예전 화면은 AI 처리 동의만 기록할 수 있어, 서비스 제공의 기본 근거인 수집·이용 동의는 API로만 남길 수 있었다.
const CONSENT_UI: Record<ConsentType, {
  label: string;
  field: "ai_consent" | "personal_info_consent";
  confirm: string;
  revokeConfirm: string;
}> = {
  personal_info: {
    label: "개인정보 수집·이용 동의",
    field: "personal_info_consent",
    confirm: "동의서 원본은 사업장에서 보관해 주세요.",
    revokeConfirm: "철회 후에는 이 근로자의 개인정보를 더 쓰지 말고, 필요하면 내보내기 후 삭제해 주세요.",
  },
  ai_processing: {
    label: "AI 처리(국외 이전) 동의",
    field: "ai_consent",
    confirm: "동의서 원본은 사업장에서 보관해 주세요. 동의하면 AI 코칭에 이 근로자의 수행 기록이 쓰입니다.",
    revokeConfirm: "이후 AI 코칭은 기본 규칙 제안만 나와요.",
  },
};

export default function WorkersPage() {
  const [workers, setWorkers] = useState<Worker[]>([]);
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // 근로자 추가 결과는 추가 폼 바로 아래에 보여 준다. 화면 위쪽 배너에 띄우면 폼을 보고 있는 사업주가
  // 오류를 못 보고 "추가가 안 된다"고 느꼈다(사용자 피드백). 다른 동작의 결과는 위쪽 배너를 그대로 쓴다.
  const [addError, setAddError] = useState<string | null>(null);
  const [addNotice, setAddNotice] = useState<string | null>(null);
  const [workplaceCode, setWorkplaceCode] = useState<string | null>(null);
  // 근로자별 메모 입력 중인 값. 저장 버튼을 누를 때만 서버로 보낸다.
  const [noteDrafts, setNoteDrafts] = useState<Record<string, string>>({});
  // 삭제된 근로자 이름이 남아 AI 기능이 꺼진 직무(삭제 응답 name_mentions). 직무 검토 화면으로 가서 고치게 링크를 건다.
  const [reviewTasks, setReviewTasks] = useState<{ id: string; title: string }[]>([]);

  useEffect(() => {
    // 사업장 코드는 근로자 기기에 한 번 입력해 두는 값이다. 못 불러와도 근로자 관리는 계속 쓸 수 있게
    // 목록 오류와 분리해 조용히 넘긴다.
    api.workplace()
      .then((wp) => setWorkplaceCode(wp.workplace_code))
      .catch(() => setWorkplaceCode(null));
  }, []);

  useEffect(() => {
    api.listWorkers()
      .then(setWorkers)
      .catch((e) =>
        setError(e instanceof AuthError ? "다시 로그인해 주세요." : e instanceof Error ? e.message : "근로자 목록을 불러오지 못했습니다.")
      )
      .finally(() => setLoading(false));
  }, []);

  async function addWorker() {
    setAddNotice(null);
    if (!name.trim()) {
      setAddError("이름을 입력해 주세요.");
      return;
    }
    // 서버(schemas.WorkerCreate)와 같은 규칙: 이름의 핵심(괄호·숫자·한 글자 영문 꼬리표·문장부호를 뗀 부분)이
    // 한 글자면 AI로 보낼 글에서 가릴 수 없어 받지 않는다("민(주방)"·"민 B"도 핵심은 "민" 한 글자다).
    if (nameCoreLength(name) < 2) {
      setAddError("이름은 두 글자 이상으로 입력해 주세요(괄호·숫자·한 글자 영문 꼬리표·문장부호는 세지 않아요). 한 글자 이름은 AI로 보낼 때 가릴 수 없어요.");
      return;
    }
    // "민 팀장"·"민AB"·"Lee 민"도 사람들이 부르는 이름은 한 글자 "민"이다(서버도 같은 규칙으로 거절한다).
    if (oneCharHangulPart(name)) {
      setAddError(ONE_CHAR_PART_MESSAGE);
      return;
    }
    if (code.trim() && !CODE_RE.test(code.trim())) {
      setAddError("접속 코드는 4~12자리 숫자로 정해 주세요. 비워 두면 자동으로 만들어요.");
      return;
    }
    setBusy(true);
    setAddError(null);
    try {
      const w = await api.createWorker(name.trim(), code.trim() || undefined);
      setWorkers((prev) => [...prev, w]);
      setName("");
      setCode("");
      setAddNotice(`근로자 '${w.display_name}'을(를) 추가했습니다. 접속 코드: ${w.access_code} (근로자에게 알려 주세요)`);
    } catch (e) {
      setAddError(e instanceof Error ? e.message : "근로자 추가에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  async function reissueCode(id: string, displayName: string) {
    if (!window.confirm(`'${displayName}'의 접속 코드를 새로 만들까요?\n예전 코드로는 더 이상 로그인할 수 없어요.`)) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      const w = await api.reissueAccessCode(id);
      setWorkers((prev) => prev.map((x) => (x.id === id ? w : x)));
      setNotice(`'${w.display_name}'의 새 접속 코드: ${w.access_code} (근로자에게 알려 주세요)`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "접속 코드를 바꾸지 못했습니다.");
    }
  }

  function replaceWorker(w: Worker) {
    setWorkers((prev) => prev.map((x) => (x.id === w.id ? { ...x, ...w } : x)));
  }

  async function exportWorker(id: string, displayName: string) {
    setError(null);
    setNotice(null);
    try {
      const data = await api.exportWorker(id);
      downloadJson(`worker-${id.slice(0, 8)}.json`, data);
      setNotice(`'${displayName}'의 데이터를 내보냈어요. 파일에 개인정보가 들어 있으니 안전하게 보관해 주세요.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "내보내기에 실패했습니다.");
    }
  }

  async function recordConsent(w: Worker, subject: ConsentSubject, type: ConsentType = "ai_processing") {
    const ui = CONSENT_UI[type];
    if (!window.confirm(
      `${SUBJECT_LABEL[subject]}에게서 '${w.display_name}'의 ${ui.label}를 받으셨나요?\n${ui.confirm}`,
    )) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      await api.grantConsent(w.id, type, subject);
      replaceWorker({ ...w, [ui.field]: true });
      setNotice(`'${w.display_name}'의 ${ui.label}(${SUBJECT_LABEL[subject]})를 기록했어요.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "동의를 기록하지 못했습니다.");
    }
  }

  async function revokeConsent(w: Worker, type: ConsentType = "ai_processing") {
    const ui = CONSENT_UI[type];
    if (!window.confirm(`'${w.display_name}'의 ${ui.label} 철회를 기록할까요?\n${ui.revokeConfirm}`)) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      const consents = await api.listConsents(w.id);
      const active = consents.filter((c) => c.consent_type === type && !c.revoked_at);
      await Promise.all(active.map((c) => api.revokeConsent(w.id, c.id)));
      replaceWorker({ ...w, [ui.field]: false });
      setNotice(`'${w.display_name}'의 ${ui.label} 철회를 기록했어요.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "동의 철회를 기록하지 못했습니다.");
    }
  }

  async function toggleAiNote(w: Worker, allowed: boolean) {
    setError(null);
    try {
      replaceWorker(await api.updateWorker(w.id, { ai_note_allowed: allowed }));
    } catch (e) {
      setError(e instanceof Error ? e.message : "설정을 바꾸지 못했습니다.");
    }
  }

  async function saveNote(w: Worker) {
    const note = noteDrafts[w.id] ?? w.note ?? "";
    setError(null);
    setNotice(null);
    try {
      replaceWorker(await api.updateWorker(w.id, { note }));
      setNoteDrafts(({ [w.id]: _saved, ...rest }) => {
        void _saved;
        return rest;
      });
      setNotice(`'${w.display_name}'의 메모를 저장했어요.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "메모를 저장하지 못했습니다.");
    }
  }

  async function removeWorker(id: string, displayName: string) {
    if (!window.confirm(
      `근로자 '${displayName}'을(를) 삭제할까요?\n이 근로자의 배정·수행 기록·동의 기록도 함께 지워지고 되돌릴 수 없어요.\n`
      + "직무 글은 그대로 두지만, 이 근로자 이름이 남은 글은 AI 기능이 꺼져요(고치면 다시 켜져요).\n"
      + "필요하면 먼저 '내보내기'로 데이터를 받아 두세요.",
    )) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      const result = await api.deleteWorker(id);
      setWorkers((prev) => prev.filter((w) => w.id !== id));
      // 서버는 직무 글·다른 근로자 메모를 고치지 않는다. 삭제된 이름이 남은 곳(name_mentions)은 AI 기능이 꺼지므로
      // 사업주가 고치게 알린다. 메모 플래그는 목록에도 보이게 바로 반영한다.
      const mentions = result.name_mentions ?? [];
      const taskMentions = mentions.filter((m) => m.task_id);
      const noteMentions = mentions.filter((m) => m.worker_id);
      const noteIds = new Set(noteMentions.map((m) => m.worker_id));
      setReviewTasks(taskMentions.map((m) => ({ id: m.task_id as string, title: m.title ?? "" })));
      setWorkers((prev) => prev.map((w) => (noteIds.has(w.id) ? { ...w, note_review: true } : w)));
      let message = `근로자 '${displayName}'을(를) 삭제했습니다.`;
      if (taskMentions.length > 0) {
        const titles = taskMentions.map((m) => `'${m.title}'`).join(", ");
        message += ` ${NAME_REVIEW_NOTICE}: ${titles}.`;
      }
      if (noteMentions.length > 0) {
        const names = noteMentions
          .map((m) => workers.find((w) => w.id === m.worker_id)?.display_name)
          .filter(Boolean)
          .map((n) => `'${n}'`)
          .join(", ");
        message += ` 다른 근로자 메모에도 이름이 남아 있어 그 메모는 AI로 보내지 않아요 — 고쳐 주세요${names ? `: ${names}` : ""}.`;
      }
      if (result.wal_checkpointed === false) {
        message += " 다른 화면이 데이터를 읽는 중이라 디스크 정리는 다음 정리 작업 때 끝나요.";
      }
      setNotice(message);
    } catch (e) {
      setError(e instanceof Error ? e.message : "근로자 삭제에 실패했습니다.");
    }
  }

  return (
    <div className="mx-auto max-w-3xl">
      <header className="mb-6">
        <h1 className="font-display text-2xl font-semibold text-ink-900">근로자 관리</h1>
        <p className="mt-1 text-sm text-ink-500">
          근로자를 추가·삭제하고 접속 코드를 확인합니다. 근로자는 이 코드로 로그인해요.
        </p>
      </header>

      {workplaceCode && (
        <section className="mb-6 rounded-2xl border border-paper-200 bg-white p-5 shadow-sm">
          <h2 className="text-sm font-bold text-ink-900">사업장 코드</h2>
          <p className="mt-2 font-display text-3xl font-semibold tracking-[0.3em] text-ink-900">{workplaceCode}</p>
          <p className="mt-2 text-xs text-ink-500">
            근로자 기기의 로그인 화면(근로자 탭)에 이 코드를 한 번 입력해 두세요. 그다음부터 근로자는 자기 접속 코드만 누르면 돼요.
          </p>
        </section>
      )}

      {error && <div role="alert" className="mb-4 rounded-lg bg-red-50 p-3 text-sm text-red-800">{error}</div>}
      {notice && <div role="status" className="mb-4 rounded-lg bg-green-50 p-3 text-sm text-green-800">{notice}</div>}
      {reviewTasks.length > 0 && (
        <ul aria-label="고쳐야 할 직무" className="mb-4 space-y-1 rounded-lg bg-amber-50 p-3 text-sm text-amber-900">
          {reviewTasks.map((t) => (
            <li key={t.id}>
              <a className="font-semibold underline" href={`/manager?task=${encodeURIComponent(t.id)}`}>
                &apos;{t.title}&apos; 고치기
              </a>
            </li>
          ))}
        </ul>
      )}

      <section className="mb-6 rounded-2xl border border-paper-200 bg-white p-5 shadow-sm">
        <h2 className="mb-3 text-sm font-bold text-ink-900">근로자 추가</h2>
        <div className="flex flex-wrap items-center gap-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="이름 (예: 홍길동)"
            aria-label="근로자 이름"
            className="rounded-lg border border-paper-200 px-3 py-2 text-sm focus:border-moss-500 focus:outline-none"
          />
          <input
            value={code}
            onChange={(e) => setCode(e.target.value)}
            placeholder="접속 코드 (비우면 자동)"
            aria-label="접속 코드"
            inputMode="numeric"
            className="rounded-lg border border-paper-200 px-3 py-2 text-sm focus:border-moss-500 focus:outline-none"
          />
          <button
            onClick={addWorker}
            disabled={busy || !name.trim()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-moss-500 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
          >
            <UserPlus size={15} />
            추가
          </button>
        </div>
        <p className="mt-2 text-xs text-ink-500">
          이름은 괄호·숫자·한 글자 영문 꼬리표(예: &quot;민(주방)&quot;, &quot;민 B&quot;)를 뺀 부분이 두 글자 이상이어야 해요.
        </p>
        <p className="mt-1 text-xs text-ink-500">
          접속 코드를 비워 두면 겹치지 않는 6자리 숫자를 자동으로 만들어요. 직접 정할 때는 4~12자리 숫자로 입력해 주세요.
        </p>
        {addError && <div role="alert" className="mt-3 rounded-lg bg-red-50 p-3 text-sm text-red-800">{addError}</div>}
        {addNotice && <div role="status" className="mt-3 rounded-lg bg-green-50 p-3 text-sm text-green-800">{addNotice}</div>}
      </section>

      <section className="rounded-2xl border border-paper-200 bg-white p-5 shadow-sm">
        <h2 className="mb-3 text-sm font-bold text-ink-900">
          등록된 근로자{workers.length > 0 && <span className="ml-1 text-ink-500">({workers.length}명)</span>}
        </h2>
        {loading ? (
          <p className="text-sm text-ink-500">불러오는 중…</p>
        ) : workers.length === 0 ? (
          <p className="text-sm text-ink-500">아직 등록된 근로자가 없습니다. 위에서 추가해 주세요.</p>
        ) : (
          <ul className="divide-y divide-paper-200">
            {workers.map((w) => (
              <li key={w.id} className="py-3">
                <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <div className="flex h-9 w-9 items-center justify-center rounded-full bg-paper-100 text-ink-500">
                    <UserRound size={17} />
                  </div>
                  <div>
                    <p className="text-sm font-semibold text-ink-900">{w.display_name}</p>
                    <p className="text-xs text-ink-500">
                      접속 코드 <span className="font-semibold tracking-widest text-ink-900">{accessCodeText(w)}</span>
                      {!w.access_code && <span className="ml-1.5">({ACCESS_CODE_UNKNOWN_HINT})</span>}
                      {isWeakCode(w) && (
                        <span className="ml-1.5 font-semibold text-signal-red">짧은 코드예요 — 새로 만들어 주세요</span>
                      )}
                    </p>
                    {w.note_review && (
                      <p className="text-xs font-semibold text-signal-red">
                        메모에 삭제된 근로자 이름이 남아 있어 AI 기능이 꺼져 있습니다 — 고쳐 주세요.
                      </p>
                    )}
                    {w.name_ambiguous && (
                      // 일반 낱말과 같은 이름은 같은 글자의 낱말까지 가려지고, 예전 한 글자 이름은 다 가리지 못한다.
                      <p className="text-xs text-signal-red">
                        {nameCoreLength(w.display_name) < 2 || oneCharHangulPart(w.display_name)
                          ? "한 글자 이름은 AI로 보낼 때 다 가리지 못해요. 두 글자 이상으로 바꿔 주세요."
                          : "이름이 일반 낱말과 같아 AI로 보낼 때 같은 글자의 낱말도 가려져요. 직무 문장에는 이름 대신 '근로자'라고 써 주세요."}
                      </p>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-2">
                <button
                  onClick={() => reissueCode(w.id, w.display_name)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-paper-200 px-3 py-1.5 text-sm font-medium text-ink-700 hover:bg-paper-100"
                  aria-label={`근로자 ${w.display_name} 접속 코드 새로 만들기`}
                >
                  <KeyRound size={14} />
                  코드 새로 만들기
                </button>
                <button
                  onClick={() => exportWorker(w.id, w.display_name)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-paper-200 px-3 py-1.5 text-sm font-medium text-ink-700 hover:bg-paper-100"
                  aria-label={`근로자 ${w.display_name} 데이터 내보내기`}
                >
                  <Download size={14} />
                  내보내기
                </button>
                <button
                  onClick={() => removeWorker(w.id, w.display_name)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-paper-200 px-3 py-1.5 text-sm font-medium text-signal-red hover:bg-signal-red/5"
                  aria-label={`근로자 ${w.display_name} 삭제`}
                >
                  <Trash2 size={14} />
                  삭제
                </button>
                </div>
                </div>
                {/* 개인정보·AI 설정. 동의가 없으면 이 근로자의 기록은 해외 AI로 보내지 않는다(서버가 막는다). */}
                <div className="mt-3 space-y-2 rounded-xl bg-paper-100 px-3 py-2 text-xs text-ink-700">
                  {/* 서비스 이용의 기본 근거. 상태 문구를 AI 처리 줄("기록됨/없음")과 다르게 둬 두 줄을 헷갈리지 않게 한다. */}
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      개인정보 수집·이용 동의:{" "}
                      <strong className={w.personal_info_consent ? "text-moss-600" : "text-ink-500"}>
                        {w.personal_info_consent ? "받음" : "미기록"}
                      </strong>
                    </span>
                    {w.personal_info_consent ? (
                      <button
                        onClick={() => revokeConsent(w, "personal_info")}
                        className="rounded-lg border border-paper-200 bg-white px-2 py-1 font-medium"
                        aria-label={`근로자 ${w.display_name} 개인정보 수집·이용 동의 철회 기록`}
                      >
                        동의 철회 기록
                      </button>
                    ) : (
                      (["self", "guardian"] as const).map((subject) => (
                        <button
                          key={subject}
                          onClick={() => recordConsent(w, subject, "personal_info")}
                          className="rounded-lg border border-paper-200 bg-white px-2 py-1 font-medium"
                          aria-label={`근로자 ${w.display_name} ${SUBJECT_LABEL[subject]} 개인정보 수집·이용 동의 기록`}
                        >
                          {SUBJECT_LABEL[subject]} 동의 받음
                        </button>
                      ))
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      AI 처리 동의:{" "}
                      <strong className={w.ai_consent ? "text-moss-600" : "text-ink-500"}>
                        {w.ai_consent ? "기록됨" : "없음"}
                      </strong>
                    </span>
                    {w.ai_consent ? (
                      <button
                        onClick={() => revokeConsent(w)}
                        className="rounded-lg border border-paper-200 bg-white px-2 py-1 font-medium"
                        aria-label={`근로자 ${w.display_name} AI 처리 동의 철회 기록`}
                      >
                        동의 철회 기록
                      </button>
                    ) : (
                      (["self", "guardian"] as const).map((subject) => (
                        <button
                          key={subject}
                          onClick={() => recordConsent(w, subject)}
                          className="rounded-lg border border-paper-200 bg-white px-2 py-1 font-medium"
                          aria-label={`근로자 ${w.display_name} ${SUBJECT_LABEL[subject]} 동의 기록`}
                        >
                          {SUBJECT_LABEL[subject]} 동의 받음
                        </button>
                      ))
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={noteDrafts[w.id] ?? w.note ?? ""}
                      onChange={(e) => setNoteDrafts((prev) => ({ ...prev, [w.id]: e.target.value }))}
                      placeholder="근로자 특성 메모 (예: 그림을 선호함)"
                      aria-label={`근로자 ${w.display_name} 메모`}
                      maxLength={300}
                      className="min-w-0 flex-1 rounded-lg border border-paper-200 bg-white px-2 py-1"
                    />
                    <button
                      onClick={() => saveNote(w)}
                      disabled={noteDrafts[w.id] === undefined}
                      className="rounded-lg border border-paper-200 bg-white px-2 py-1 font-medium disabled:opacity-50"
                      aria-label={`근로자 ${w.display_name} 메모 저장`}
                    >
                      메모 저장
                    </button>
                    <label className="inline-flex items-center gap-1">
                      <input
                        type="checkbox"
                        checked={!!w.ai_note_allowed}
                        onChange={(e) => toggleAiNote(w, e.target.checked)}
                        aria-label={`근로자 ${w.display_name} AI 코칭에 메모 사용`}
                      />
                      AI 코칭에 메모 사용
                    </label>
                  </div>
                  {w.ai_note_allowed && !w.ai_consent && (
                    <p className="text-ink-500">AI 처리 동의가 기록되기 전에는 메모를 AI에 보내지 않아요.</p>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
