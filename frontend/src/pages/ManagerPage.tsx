import { useEffect, useRef, useState } from "react";
import { GripVertical, Plus, Trash2 } from "lucide-react";
import { api, type AacMatch, type Step, type StepSymbolCandidates, type Task, type Worker } from "../api";
import { ActionChip } from "../actions";
import { accessCodeText } from "../workerCodes";
import { mergeStepMedia, useMediaRefresh } from "../media";
import { cn } from "../cn";
import SplitHint from "../components/SplitHint";
import AutoSplitNote from "../components/AutoSplitNote";

const SAMPLE =
  "예: 택배 상자를 크기별로 분류하고, 큰 상자는 A구역으로 옮겨주세요. 그리고 5개씩 쌓아주세요. 마지막에 수량을 확인하세요.";

export default function ManagerPage() {
  const [rawInput, setRawInput] = useState("");
  const [businessType, setBusinessType] = useState("");
  const [workEnvironment, setWorkEnvironment] = useState("");
  const [workerNote, setWorkerNote] = useState("");
  // 맞춤 대상 근로자. 근로자 특성 메모는 이 근로자가 "AI 코칭에 메모 사용"을 허용하고 AI 처리 동의가
  // 기록된 경우에만 서버가 AI로 보낸다(그 밖에는 서버가 메모를 버린다).
  const [noteWorkerId, setNoteWorkerId] = useState("");
  const [task, setTask] = useState<Task | null>(null);
  // 업로드 사진의 서명 URL은 만료된다(검토 화면을 오래 열어 둔 경우). 못 불러오면 직무를 다시 받아 URL만 바꾼다.
  const onMediaError = useMediaRefresh(async () => {
    if (!task) return;
    const fresh = await api.getTask(task.id);
    setTask((cur) => (cur && cur.id === fresh.id ? mergeStepMedia([cur], [fresh])[0] : cur));
  });
  const [aacQuery, setAacQuery] = useState("");

  const [aacResult, setAacResult] = useState<{
    query: string;
    matches: {
      asset_id: string;
      group_id: string;
      job: string;
      asset_type: string;
      label: string;
      image_url: string;
      score: number;
    }[];
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // 1:N — 사업주의 근로자 목록 + 배정 대상(여러 명) 선택 + 인라인 추가
  const [workers, setWorkers] = useState<Worker[]>([]);
  const [selectedWorkerIds, setSelectedWorkerIds] = useState<Set<string>>(new Set());
  const [newWorkerName, setNewWorkerName] = useState("");
  const [newWorkerCode, setNewWorkerCode] = useState("");
  // 인라인 근로자 추가 결과는 그 입력칸 바로 아래에 보여 준다. 화면 맨 위 배너에 띄우면 아래쪽 폼을 보고 있는
  // 사업주에게 보이지 않았다(사용자 피드백). 배정 결과(assignFeedback)와 같은 방식이다.
  const [addWorkerFeedback, setAddWorkerFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  // "보내기" 결과를 버튼 바로 아래에도 보여준다 — 상단 배너(notice)는 직무 내용이 길면
  // 스크롤 밖으로 벗어나 눈에 안 띄기 때문에(실사용에서 발견), 버튼 옆에 한 번 더 알려준다.
  const [assignFeedback, setAssignFeedback] = useState<{ ok: boolean; text: string } | null>(null);
  const assignFeedbackTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => { if (assignFeedbackTimer.current) clearTimeout(assignFeedbackTimer.current); }, []);

  function flashAssignFeedback(ok: boolean, text: string) {
    setAssignFeedback({ ok, text });
    if (assignFeedbackTimer.current) clearTimeout(assignFeedbackTimer.current);
    // 성공 메시지는 잠시 후 저절로 사라진다(계속 남아 있으면 "또 보낸 건가?" 헷갈릴 수 있어서).
    // 실패 메시지는 사용자가 알아챌 때까지 남겨둔다.
    if (ok) assignFeedbackTimer.current = setTimeout(() => setAssignFeedback(null), 5000);
  }

  function toggleWorkerSelected(id: string) {
    setSelectedWorkerIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  // 그림을 자동으로 못 고른 단계의 후보 목록 (stepId -> 후보/사유)
  const [stepCandidates, setStepCandidates] = useState<Record<string, StepSymbolCandidates>>({});
  // 사업주가 "맞다"고 확인한 단계. 자동으로 고른 그림은 최종 평가에서 약 10%가 틀렸다 —
  // 확인 없이 게시하면 틀린 그림이 그대로 근로자에게 간다. 직접 고른 후보·사진은 이미 본 것이라 확인으로 친다.
  const [confirmedSteps, setConfirmedSteps] = useState<Set<string>>(new Set());
  const confirmStep = (stepId: string) =>
    setConfirmedSteps((prev) => new Set(prev).add(stepId));
  const unconfirmStep = (stepId: string) =>
    setConfirmedSteps((prev) => {
      const next = new Set(prev);
      next.delete(stepId);
      return next;
    });

  // 단계 드래그 정렬 + 단계 직접 추가
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null);
  const [newStepSentence, setNewStepSentence] = useState("");

  useEffect(() => {
    api.listWorkers()
      .then((ws) => {
        setWorkers(ws);
        if (ws.length) setSelectedWorkerIds((cur) => (cur.size ? cur : new Set([ws[0].id])));
      })
      .catch(() => {
        // 근로자 목록 로드 실패는 직무 작성 자체를 막지 않는다.
      });
  }, []);

  // 자동으로 고른 그림 중 아직 확인하지 않은 단계. 이미 게시한 직무는 다시 막지 않는다.
  const needsConfirm = (s: Step) =>
    !!task && task.status !== "published" && !!s.symbol_url
    && s.symbol_source === "LOCAL_AAC" && !confirmedSteps.has(s.id);
  const unconfirmedCount = task ? task.steps.filter(needsConfirm).length : 0;
  // AI가 자동으로 나눈 문장 중 아직 확인·수정하지 않은 단계. 틀린 문장은 틀린 그림보다 근로자에게 해롭다 —
  // 그림과 같이 확인 전에는 보내지 않는다. 문장을 고치거나 "확인했어요"를 누르면 서버가 표시를 지운다.
  const unconfirmedSplitCount = task && task.status !== "published"
    ? task.steps.filter((s) => s.split_reason === "auto_split").length : 0;

  async function handleDecompose() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      setConfirmedSteps(new Set());
      setTask(await api.createTask(rawInput, {
        business_type: businessType.trim() || undefined,
        work_environment: workEnvironment.trim() || undefined,
        worker_note: workerNote.trim() || undefined,
        worker_id: noteWorkerId || undefined,
      }));
    } catch (e) {
      setError(e instanceof Error ? e.message : "분해에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  // 그림이 안 붙은 단계의 후보를 가져온다. 서버가 자동 채택을 못 한 경우
  // (후보 점수가 붙어 있어 고르지 못함) 사업주가 직접 고를 수 있게 한다.
  useEffect(() => {
    if (!task) return;
    let cancelled = false;
    const pending = task.steps.filter((s) => s.needs_fallback && !stepCandidates[s.id]);
    if (pending.length === 0) return;

    (async () => {
      const fetched = await Promise.all(
        pending.map((s) =>
          api.stepSymbolCandidates(task.id, s.id).catch(
            // 실패해도 빈 결과를 기록해 둔다. 기록하지 않으면 이 단계가 계속
            // pending으로 남아 effect가 무한히 다시 조회한다.
            (): StepSymbolCandidates => ({
              step_id: s.id,
              reason: "no_candidate",
              candidates: [],
            }),
          ),
        ),
      );
      if (cancelled) return;
      setStepCandidates((prev) => {
        const next = { ...prev };
        fetched.forEach((c) => {
          next[c.step_id] = c;
        });
        return next;
      });
    })();

    return () => {
      cancelled = true;
    };
  }, [task, stepCandidates]);

  async function handleEditSentence(stepId: string, sentence: string) {
    if (!task) return;
    const updated = await api.updateStep(task.id, stepId, { sentence });
    setTask({
      ...task,
      steps: task.steps.map((s) => (s.id === stepId ? updated : s)),
    });
    // 문장이 바뀌면 그림이 여전히 맞는지 다시 봐야 한다.
    unconfirmStep(stepId);
    // 문장이 바뀌면 후보도 달라진다. 캐시를 버려 다시 받아오게 한다.
    setStepCandidates((prev) => {
      const next = { ...prev };
      delete next[stepId];
      return next;
    });
  }

  // 나누기·닫기 뒤에 초점을 옮길 단계 번호. 힌트가 사라지면 초점을 둘 곳이 없어 키보드·화면 읽기 사용자가
  // 자리를 잃는다 — 그 단계(나눴으면 새 첫 단계)의 문장 칸으로 옮긴다.
  const focusOrder = useRef<number | null>(null);
  useEffect(() => {
    if (focusOrder.current === null) return;
    const el = document.querySelector<HTMLInputElement>(`input[aria-label="${focusOrder.current}단계 문장"]`);
    focusOrder.current = null;
    el?.focus();
  }, [task]);

  // 나누기 힌트: 사업주가 고친 문장들로 이 단계를 바꾼다(한 단계 = 그림 하나). 서버가 새 단계마다 그림·음성을 붙인다.
  async function handleSplitStep(stepId: string, sentences: string[]) {
    if (!task) return;
    setBusy(true);
    setError(null);
    const order = task.steps.find((s) => s.id === stepId)?.order ?? null;
    try {
      const next = await api.splitStep(task.id, stepId, sentences);
      focusOrder.current = order;
      setTask(next);
      unconfirmStep(stepId);
      setStepCandidates((prev) => {
        const next = { ...prev };
        delete next[stepId];
        return next;
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "단계 나누기에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  // AI가 나눈 단계들을 원래 문장 한 단계로 되돌린다. 나눴던 문장은 나누기 초안으로 남는다.
  async function handleUnsplit(stepId: string) {
    if (!task) return;
    setBusy(true);
    setError(null);
    const at = task.steps.find((s) => s.id === stepId);
    // 되돌린 단계는 함께 나뉜 단계들 중 첫 단계 자리에 들어간다.
    const order = at?.split_source
      ? Math.min(...task.steps.filter((s) => s.split_source === at.split_source).map((s) => s.order))
      : at?.order ?? null;
    try {
      const next = await api.unsplitStep(task.id, stepId);
      focusOrder.current = order;
      setTask(next);
    } catch (e) {
      setError(e instanceof Error ? e.message : "원래 문장으로 되돌리지 못했습니다.");
    } finally {
      setBusy(false);
    }
  }

  async function handleDismissSplit(stepId: string) {
    if (!task) return;
    setError(null);
    try {
      const updated = await api.updateStep(task.id, stepId, { dismiss_split: true });
      focusOrder.current = updated.order;
      setTask({ ...task, steps: task.steps.map((s) => (s.id === stepId ? updated : s)) });
    } catch (e) {
      setError(e instanceof Error ? e.message : "힌트를 닫지 못했습니다.");
    }
  }

  async function handlePickCandidate(stepId: string, match: AacMatch) {
    if (!task) return;
    setError(null);
    try {
      const updated = await api.updateStep(task.id, stepId, {
        symbol_url: match.image_url,
        symbol_source: "LOCAL_AAC",
      });
      setTask({ ...task, steps: task.steps.map((s) => (s.id === stepId ? updated : s)) });
      confirmStep(stepId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "그림 선택에 실패했습니다.");
    }
  }

  async function handleUploadPhoto(stepId: string, file: File) {
    if (!task) return;
    setError(null);
    try {
      const updated = await api.uploadStepPhoto(task.id, stepId, file);
      setTask({ ...task, steps: task.steps.map((s) => (s.id === stepId ? updated : s)) });
      confirmStep(stepId);
    } catch (e) {
      setError(e instanceof Error ? e.message : "사진 업로드에 실패했습니다.");
    }
  }

  async function handleDeleteStep(stepId: string) {
    if (!task) return;
    if (task.steps.length <= 1) {
      setError("마지막 단계는 삭제할 수 없습니다.");
      return;
    }
    if (!window.confirm("이 단계를 삭제할까요?")) return;
    setError(null);
    try {
      setTask(await api.deleteStep(task.id, stepId));
    } catch (e) {
      setError(e instanceof Error ? e.message : "단계 삭제에 실패했습니다.");
    }
  }

  // 드래그로 놓았을 때: 로컬 순서를 즉시 반영(낙관적)하고 서버에 확정 요청.
  async function handleDropOn(toIndex: number) {
    const from = dragIndex;
    setDragIndex(null);
    setDragOverIndex(null);
    if (from === null || from === toIndex || !task) return;
    const reordered = [...task.steps];
    const [moved] = reordered.splice(from, 1);
    reordered.splice(toIndex, 0, moved);
    const prev = task;
    setTask({ ...task, steps: reordered.map((s, i) => ({ ...s, order: i + 1 })) });
    setError(null);
    try {
      setTask(await api.reorderSteps(task.id, reordered.map((s) => s.id)));
    } catch (e) {
      setTask(prev); // 실패 시 원래 순서로 원복
      setError(e instanceof Error ? e.message : "순서 변경에 실패했습니다.");
    }
  }

  async function handleAddStep() {
    if (!task || !newStepSentence.trim()) return;
    setBusy(true);
    setError(null);
    try {
      setTask(await api.addStep(task.id, newStepSentence.trim()));
      setNewStepSentence("");
    } catch (e) {
      setError(e instanceof Error ? e.message : "단계 추가에 실패했습니다.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemovePhoto(stepId: string) {
    if (!task) return;
    setError(null);
    try {
      const updated = await api.removeStepPhoto(task.id, stepId);
      setTask({ ...task, steps: task.steps.map((s) => (s.id === stepId ? updated : s)) });
    } catch (e) {
      setError(e instanceof Error ? e.message : "사진 제거에 실패했습니다.");
    }
  }

  async function handleAddWorker() {
    if (!newWorkerName.trim()) {
      setAddWorkerFeedback({ ok: false, text: "근로자 이름을 입력해 주세요." });
      return;
    }
    if (newWorkerCode.trim() && !/^\d{4,12}$/.test(newWorkerCode.trim())) {
      setAddWorkerFeedback({ ok: false, text: "접속 코드는 4~12자리 숫자로 정해 주세요. 비워 두면 자동으로 만들어요." });
      return;
    }
    setBusy(true);
    setAddWorkerFeedback(null);
    try {
      const w = await api.createWorker(newWorkerName.trim(), newWorkerCode.trim() || undefined);
      setWorkers((prev) => [...prev, w]);
      setSelectedWorkerIds((prev) => new Set(prev).add(w.id));
      setNewWorkerName("");
      setNewWorkerCode("");
      setAddWorkerFeedback({ ok: true, text: `근로자 '${w.display_name}'을(를) 추가했습니다. 접속 코드: ${w.access_code} (근로자에게 알려 주세요)` });
    } catch (e) {
      setAddWorkerFeedback({ ok: false, text: e instanceof Error ? e.message : "근로자 추가에 실패했습니다." });
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteWorker(workerId: string, name: string) {
    if (!window.confirm(`근로자 '${name}'을(를) 삭제할까요?\n이 근로자의 배정·수행 기록도 함께 삭제됩니다.`)) {
      return;
    }
    setError(null);
    setNotice(null);
    try {
      await api.deleteWorker(workerId);
      const remaining = workers.filter((w) => w.id !== workerId);
      setWorkers(remaining);
      setSelectedWorkerIds((prev) => {
        if (!prev.has(workerId)) return prev;
        const next = new Set(prev);
        next.delete(workerId);
        return next;
      });
      setNotice(`근로자 '${name}'을(를) 삭제했습니다.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "근로자 삭제에 실패했습니다.");
    }
  }

  async function handlePublishAndAssign() {
    if (!task) return;
    if (unconfirmedSplitCount > 0) {
      flashAssignFeedback(false, `AI가 나눈 문장 ${unconfirmedSplitCount}개를 먼저 확인해 주세요.`);
      return;
    }
    if (unconfirmedCount > 0) {
      flashAssignFeedback(false, `자동으로 고른 그림 ${unconfirmedCount}장이 문장과 맞는지 먼저 확인해 주세요.`);
      return;
    }
    if (selectedWorkerIds.size === 0) {
      flashAssignFeedback(false, "보낼 근로자를 한 명 이상 선택해 주세요.");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    setAssignFeedback(null);
    try {
      if (task.status !== "published") {
        await api.publish(task.id);
        setTask({ ...task, status: "published" });
      }
      const ids = [...selectedWorkerIds];
      const result = await api.assign(task.id, ids);
      const names = workers.filter((w) => selectedWorkerIds.has(w.id)).map((w) => w.display_name);
      const text = `✓ ${names.join(", ")}님에게 보냈습니다(${result.length}명). 다른 근로자에게도 더 보낼 수 있어요.`;
      setNotice(text);
      flashAssignFeedback(true, text);
    } catch (e) {
      const text = e instanceof Error ? e.message : "게시/배정에 실패했습니다.";
      setError(text);
      flashAssignFeedback(false, text);
    } finally {
      setBusy(false);
    }
  }

  async function handleAacSearch() {
    if (!aacQuery.trim()) return;

    try {
      setBusy(true);
      setError(null);

      const result = await api.searchAac(
        aacQuery.trim(),
        undefined,
        5,
      );

      setAacResult(result);
    } catch (e) {
      setError(
        e instanceof Error
          ? e.message
          : "그림 검색에 실패했습니다.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      {error && (
        <div role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-800">
          {error}
        </div>
      )}
      {notice && (
        <div role="status" className="rounded-lg bg-green-50 p-3 text-sm text-green-800">
          {notice}
        </div>
      )}

      {/* 단계로 나누기 전에는 2단 그리드가 오른쪽을 빈 채로 예약해 화면 오른쪽이 통째로 비어 보였다.
          직무가 생기기 전에는 입력·검색이 전체 폭을 쓰고, 생긴 뒤에만 왼쪽 380px + 오른쪽 검토로 나눈다. */}
      <div className={task
        ? "grid grid-cols-1 gap-6 lg:grid-cols-[380px_1fr] lg:items-start"
        : "flex flex-col gap-6"}
      >
        <div className="space-y-6">
      <section>
        <h1 className="text-xl font-bold text-slate-900">오늘 직무 입력</h1>
        <p className="mt-1 text-sm text-slate-600">
          평소 말하듯 적으면, 각 단계로 나눠 그림과 음성을 붙입니다.
        </p>
        <textarea
          className="mt-3 w-full rounded-lg border border-slate-300 p-3 text-base"
          rows={4}
          value={rawInput}
          onChange={(e) => setRawInput(e.target.value)}
          placeholder={SAMPLE}
          aria-label="직무 내용"
        />
        <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
          <input
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
            value={businessType} onChange={(e) => setBusinessType(e.target.value)}
            placeholder="업종 (예: 물류, 카페)" aria-label="업종"
          />
          <input
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
            value={workEnvironment} onChange={(e) => setWorkEnvironment(e.target.value)}
            placeholder="작업 환경 (예: 창고, 미끄러운 바닥)" aria-label="작업 환경"
          />
          <input
            className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
            value={workerNote} onChange={(e) => setWorkerNote(e.target.value)}
            placeholder="근로자 특성 (예: 그림 선호)" aria-label="근로자 특성"
          />
        </div>
        {workers.length > 0 && (
          <select
            className="mt-2 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            value={noteWorkerId}
            onChange={(e) => setNoteWorkerId(e.target.value)}
            aria-label="맞춤 대상 근로자"
          >
            <option value="">맞춤 대상 근로자 (선택)</option>
            {workers.map((w) => (
              <option key={w.id} value={w.id}>{w.display_name}</option>
            ))}
          </select>
        )}
        <p className="mt-1 text-xs text-slate-400">
          업종·환경·근로자 특성을 적으면 AI가 더 맞춤형으로 단계를 나눕니다(선택).
          근로자 특성은 맞춤 대상 근로자가 'AI 코칭에 메모 사용'을 허용하고 AI 처리 동의가 기록된 경우에만 AI에 전달돼요.
          근로자 이름은 AI에 보내기 전에 '근로자 A'처럼 바꿔 보냅니다.
        </p>
        <button
          onClick={handleDecompose}
          disabled={busy || !rawInput.trim()}
          className="mt-3 rounded-lg bg-blue-700 px-4 py-2 font-semibold text-white disabled:opacity-50"
        >
          {busy ? "처리 중…" : "단계로 나누기"}
        </button>
      </section>

      <section className="rounded-lg border border-slate-200 bg-white p-4">
        <h2 className="text-lg font-bold text-slate-900">
          그림 카드 검색
        </h2>

        <p className="mt-1 text-sm text-slate-600">
          직무별 그림 카드 중 작업 문장과 가장 가까운 그림을 찾아 줍니다.
        </p>

        <div className="mt-3 flex gap-2">
          <input
            className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-base"
            value={aacQuery}
            onChange={(e) => setAacQuery(e.target.value)}
            aria-label="그림 검색어"
            placeholder="예: 상품을 선반에 놓는다"
          />

          <button
            onClick={handleAacSearch}
            disabled={busy || !aacQuery.trim()}
            className="rounded-lg bg-slate-900 px-4 py-2 font-semibold text-white disabled:opacity-50"
          >
            검색
          </button>
        </div>

        {aacResult && (
          <div className="mt-4 space-y-3">
            <div className="text-sm text-slate-600">
              검색어: {aacResult.query}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {aacResult.matches.map((match) => (
                <a
                  key={match.asset_id}
                  href={match.image_url}
                  target="_blank"
                  rel="noreferrer"
                  className="rounded-lg border border-slate-200 p-3 hover:bg-slate-50"
                >
                  <img
                    src={match.image_url}
                    alt={match.label}
                    className="h-32 w-full rounded border border-slate-100 object-contain"
                  />

                  <div className="mt-2 text-sm font-medium text-slate-900">
                    {match.label}
                  </div>
                </a>
              ))}

              {aacResult.matches.length === 0 && (
                <div className="rounded-lg border border-dashed border-slate-300 p-3 text-sm text-slate-500">
                  결과가 없습니다.
                </div>
              )}
            </div>
          </div>
        )}
      </section>
      </div>

      {task && (
        <section>
          <h2 className="text-lg font-bold text-slate-900">
            검토 · 수정 <span className="text-sm font-normal text-slate-500">({task.steps.length}단계)</span>
          </h2>
          <p className="mt-1 text-sm text-slate-600">
            근로자가 보게 될 화면과 같은 순서입니다. 손잡이를 끌어 순서를 바꾸고, 문장을 다듬거나 단계를 추가할 수 있습니다.
          </p>
          <ol className="mt-3 space-y-3">
            {task.steps.map((s, idx) => (
              <li
                key={s.id}
                onDragOver={(e) => {
                  e.preventDefault();
                  if (dragOverIndex !== idx) setDragOverIndex(idx);
                }}
                onDrop={() => handleDropOn(idx)}
                className={cn(
                  "flex items-start gap-2 rounded-lg border bg-white p-3 transition-colors",
                  dragOverIndex === idx && dragIndex !== null && dragIndex !== idx
                    ? "border-blue-400 ring-2 ring-blue-200"
                    : "border-slate-200",
                  dragIndex === idx && "opacity-50",
                )}
              >
                <span
                  draggable
                  onDragStart={() => setDragIndex(idx)}
                  onDragEnd={() => {
                    setDragIndex(null);
                    setDragOverIndex(null);
                  }}
                  className="mt-1 cursor-grab text-slate-300 hover:text-slate-500 active:cursor-grabbing"
                  aria-label={`${s.order}단계 순서 이동 손잡이`}
                  title="드래그해서 순서 변경"
                >
                  <GripVertical size={18} />
                </span>
                <span className="mt-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-slate-100 text-sm font-bold text-slate-700">
                  {s.order}
                </span>
                <div className="flex w-16 shrink-0 flex-col items-center gap-1">
                  {s.symbol_url ? (
                    <img src={s.symbol_url} alt={s.sentence}
                         onError={() => onMediaError(s.symbol_url)}
                         className="h-16 w-16 rounded border border-slate-200 object-contain" />
                  ) : (
                    // 아래 후보 영역이 "그림 고르기"를 안내하는 동안에는 "사진 권장"을
                    // 함께 띄우지 않는다(상충). 후보가 없을 때만 사진을 권한다.
                    <div className={cn(
                      "flex h-16 w-16 items-center justify-center rounded border border-dashed text-center text-[10px]",
                      stepCandidates[s.id]?.candidates.length
                        ? "border-slate-300 bg-slate-50 text-slate-400"
                        : "border-amber-400 bg-amber-50 text-amber-700",
                    )}>
                      {stepCandidates[s.id]?.candidates.length ? "그림 선택" : "사진 권장"}
                    </div>
                  )}
                  <label className="cursor-pointer text-[11px] font-medium text-blue-700 hover:underline">
                    {s.symbol_source === "photo" ? "사진 교체" : "사진 올리기"}
                    <input
                      type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden"
                      aria-label={`${s.order}단계 사진 업로드`}
                      onChange={(e) => {
                        const f = e.target.files?.[0];
                        if (f) handleUploadPhoto(s.id, f);
                        e.target.value = "";
                      }}
                    />
                  </label>
                  {s.symbol_source === "photo" && (
                    <button onClick={() => handleRemovePhoto(s.id)}
                            className="text-[11px] text-slate-400 hover:text-slate-600 hover:underline">
                      되돌리기
                    </button>
                  )}
                </div>
                <div className="flex-1">
                  <input
                    className="w-full rounded border border-slate-200 px-2 py-1 text-base"
                    defaultValue={s.sentence}
                    aria-label={`${s.order}단계 문장`}
                    onBlur={(e) => {
                      if (e.target.value !== s.sentence) handleEditSentence(s.id, e.target.value);
                    }}
                  />
                  <div className="mt-1 flex items-center gap-2 text-xs text-slate-400">
                    <ActionChip action={s.action_type} className="text-[11px] !px-2 !py-0.5" />
                    {/* 그림이 붙은 단계만 출처를 보여준다. 폴백 상태는 아래 후보 영역이
                        이미 설명하므로 "상징: fallback"은 중복 노이즈였다. */}
                    {s.symbol_url && (
                      <span>
                        그림: {s.symbol_source === "photo" ? "직접 올린 사진" : "그림 카드"}
                      </span>
                    )}
                    {needsConfirm(s) && (
                      <button type="button" onClick={() => confirmStep(s.id)}
                              aria-label={`${s.order}단계 그림 확인`}
                              className="rounded border border-amber-400 bg-amber-50 px-2 py-0.5 text-[11px] font-semibold text-amber-800 hover:bg-amber-100">
                        자동 선택 · 그림이 맞으면 누르세요
                      </button>
                    )}
                    {task.status !== "published" && s.symbol_url && s.symbol_source === "LOCAL_AAC"
                      && confirmedSteps.has(s.id) && (
                      <span className="text-[11px] font-semibold text-emerald-700">✓ 확인함</span>
                    )}
                  </div>

                  {/* AI가 자동으로 나눈 단계 — 기계가 고쳐 쓴 문장이라 확인을 부탁한다. 게시한 뒤에는 띄우지 않는다. */}
                  {s.split_reason === "auto_split" && task.status !== "published" && (
                    <AutoSplitNote step={s} busy={busy} onConfirm={() => handleDismissSplit(s.id)}
                                   onUndo={() => handleUnsplit(s.id)} />
                  )}

                  {/* 한 단계에 동작이 둘 이상 — 나누기 제안(확정해야만 바뀐다). 게시한 뒤에는 띄우지 않는다. */}
                  {(s.split_reason === "multi_action" || s.split_reason === "negation")
                    && task.status !== "published" && (
                    <SplitHint
                      key={`${s.id}:${s.sentence}`}
                      step={s}
                      busy={busy}
                      onSplit={(sentences) => handleSplitStep(s.id, sentences)}
                      onDismiss={() => handleDismissSplit(s.id)}
                    />
                  )}

                  {/* 자동으로 못 고른 단계 — 재조회 결과에 따라 다르게 안내한다.
                      accepted : 쓸 만한 매칭을 찾음 → 한 번에 적용
                      low_margin: 비슷한 게 여럿 → 사업주가 선택
                      그 외    : 쓸 만한 그림 없음 → 현장 사진 권장 */}
                  {s.needs_fallback && stepCandidates[s.id] && (() => {
                    const sc = stepCandidates[s.id];
                    if (sc.reason === "accepted" && sc.candidates.length === 1) {
                      const c = sc.candidates[0];
                      return (
                        <div className="mt-2 flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-2">
                          <img src={c.image_url} alt={c.label}
                               className="h-14 w-14 shrink-0 rounded border border-slate-200 bg-white object-contain" />
                          <div className="min-w-0 flex-1">
                            <p className="break-keep text-[11px] font-medium text-emerald-800">
                              찾은 그림: {c.label}
                            </p>
                            <button type="button" onClick={() => handlePickCandidate(s.id, c)}
                                    className="mt-1 rounded bg-emerald-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-emerald-700">
                              이 그림 적용
                            </button>
                          </div>
                        </div>
                      );
                    }
                    if (sc.candidates.length > 0) {
                      // low_margin: 후보들이 다 그럴듯한데 순위만 못 매김
                      // low_score : 딱 맞는 건 없지만 비슷한 걸 보여주고 판단을 맡김
                      const tie = sc.reason === "low_margin";
                      return (
                        <div className="mt-2 rounded-lg border border-amber-200 bg-amber-50 p-2">
                          <p className="text-[11px] font-medium text-amber-800">
                            {tie
                              ? "비슷한 그림이 여러 개예요. 맞는 것을 골라 주세요."
                              : "딱 맞는 그림이 없어요. 아래에서 고르거나 현장 사진을 올리세요."}
                          </p>
                          <div className="mt-1.5 grid max-w-sm grid-cols-3 gap-2">
                            {sc.candidates.map((c) => (
                              <button key={c.asset_id} type="button"
                                      onClick={() => handlePickCandidate(s.id, c)}
                                      className="rounded border border-slate-200 bg-white p-1 hover:border-blue-400 hover:ring-2 hover:ring-blue-200"
                                      title={`${c.label} 선택`}>
                                <img src={c.image_url} alt={c.label}
                                     className="aspect-square w-full rounded object-contain" />
                                <span className="mt-0.5 block break-keep text-center text-[10px] leading-tight text-slate-600">
                                  {c.label}
                                </span>
                              </button>
                            ))}
                          </div>
                        </div>
                      );
                    }
                    return (
                      <p className="mt-2 text-[11px] text-amber-700">
                        맞는 그림이 없어요. 실제 현장 사진을 올리면 가장 잘 전달됩니다.
                      </p>
                    );
                  })()}
                </div>
                <button
                  onClick={() => handleDeleteStep(s.id)}
                  disabled={task.steps.length <= 1}
                  className="mt-1 shrink-0 rounded p-1.5 text-slate-300 hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-slate-300"
                  aria-label={`${s.order}단계 삭제`}
                  title={task.steps.length <= 1 ? "마지막 단계는 삭제할 수 없습니다" : "이 단계 삭제"}
                >
                  <Trash2 size={16} />
                </button>
              </li>
            ))}
          </ol>

          {/* 단계 직접 추가 — 문장을 입력하면 서버가 상징·음성을 붙여 맨 끝에 추가한다 */}
          <div className="mt-3 flex items-center gap-2">
            <input
              className="flex-1 rounded-lg border border-slate-300 px-3 py-2 text-base"
              value={newStepSentence}
              onChange={(e) => setNewStepSentence(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleAddStep();
              }}
              placeholder="단계 문장을 입력해 추가 (예: 바닥을 쓸어주세요)"
              aria-label="새 단계 문장"
            />
            <button
              onClick={handleAddStep}
              disabled={busy || !newStepSentence.trim()}
              className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 disabled:opacity-50"
            >
              <Plus size={16} /> 단계 추가
            </button>
          </div>

          <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-slate-900">근로자에게 보내기</h3>
              {workers.length > 1 && (
                <div className="flex gap-2 text-xs font-medium text-blue-700">
                  <button type="button" onClick={() => setSelectedWorkerIds(new Set(workers.map((w) => w.id)))}>
                    전체 선택
                  </button>
                  <button type="button" onClick={() => setSelectedWorkerIds(new Set())}>
                    선택 해제
                  </button>
                </div>
              )}
            </div>

            {workers.length > 0 ? (
              <>
                {/* 체크박스 — 여러 근로자를 한 번에 고를 수 있다(기존엔 한 명만 고를 수 있었음). */}
                <div className="mt-2 flex flex-wrap gap-2" role="group" aria-label="배정할 근로자 선택(여러 명 가능)">
                  {workers.map((w) => {
                    const checked = selectedWorkerIds.has(w.id);
                    return (
                      <label key={w.id}
                        className={cn("flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm",
                          checked
                            ? "border-green-600 bg-green-50 text-green-900"
                            : "border-slate-300 bg-white text-slate-700")}>
                        <input type="checkbox" className="h-4 w-4" checked={checked}
                          onChange={() => toggleWorkerSelected(w.id)} />
                        {w.display_name} (코드 {accessCodeText(w)})
                      </label>
                    );
                  })}
                </div>
                <button
                  onClick={handlePublishAndAssign}
                  disabled={busy || selectedWorkerIds.size === 0 || unconfirmedCount > 0 || unconfirmedSplitCount > 0}
                  className="mt-2 rounded-lg bg-green-700 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"
                >
                  {busy ? "처리 중…" : selectedWorkerIds.size > 1
                    ? `게시하고 ${selectedWorkerIds.size}명에게 보내기`
                    : "게시하고 보내기"}
                </button>
                {unconfirmedSplitCount > 0 && (
                  <p className="mt-2 text-sm font-semibold text-violet-800">
                    AI가 나눈 문장 {unconfirmedSplitCount}개를 확인해야 보낼 수 있어요. 문장이 맞으면 '확인했어요'를, 틀리면 고치거나 원래 문장으로 되돌려 주세요.
                  </p>
                )}
                {unconfirmedCount > 0 && (
                  <p className="mt-2 text-sm font-semibold text-amber-700">
                    자동으로 고른 그림 {unconfirmedCount}장을 확인해야 보낼 수 있어요. 틀린 그림은 후보에서 다시 고르거나 사진을 올려 주세요.
                  </p>
                )}
                {/* 버튼 바로 아래에 결과를 보여준다 — 위쪽 배너는 내용이 길면 화면 밖으로 벗어난다. */}
                {assignFeedback && (
                  <p role="status"
                    className={cn("mt-2 text-sm font-semibold",
                      assignFeedback.ok ? "text-green-700" : "text-red-700")}>
                    {assignFeedback.text}
                  </p>
                )}
              </>
            ) : (
              <p className="mt-2 text-sm text-slate-500">
                등록된 근로자가 없습니다. 아래에서 먼저 추가해 주세요.
              </p>
            )}

            {/* 인라인 근로자 추가 (1:N) — 별도 관리 화면 없이 여기서 바로 등록 */}
            <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-200 pt-3">
              <input
                value={newWorkerName} onChange={(e) => setNewWorkerName(e.target.value)}
                placeholder="새 근로자 이름" aria-label="새 근로자 이름"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
              <input
                value={newWorkerCode} onChange={(e) => setNewWorkerCode(e.target.value)}
                placeholder="접속 코드 (비우면 자동)" aria-label="새 근로자 접속 코드"
                inputMode="numeric"
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
              <button
                onClick={handleAddWorker}
                disabled={busy || !newWorkerName.trim()}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 disabled:opacity-50"
              >
                + 근로자 추가
              </button>
            </div>
            {addWorkerFeedback && (
              <p role={addWorkerFeedback.ok ? "status" : "alert"}
                className={cn("mt-2 text-sm font-semibold",
                  addWorkerFeedback.ok ? "text-green-700" : "text-red-700")}>
                {addWorkerFeedback.text}
              </p>
            )}

            {/* 등록된 근로자 목록 + 삭제 */}
            {workers.length > 0 && (
              <div className="mt-3 border-t border-slate-200 pt-3">
                <p className="mb-2 text-xs font-medium text-slate-500">등록된 근로자</p>
                <ul className="flex flex-wrap gap-2">
                  {workers.map((w) => (
                    <li
                      key={w.id}
                      className="flex items-center gap-1.5 rounded-full border border-slate-200 bg-white py-1 pl-3 pr-1.5 text-sm text-slate-700"
                    >
                      <span>
                        {w.display_name} <span className="text-slate-400">({accessCodeText(w)})</span>
                      </span>
                      <button
                        onClick={() => handleDeleteWorker(w.id, w.display_name)}
                        className="rounded-full p-0.5 text-slate-300 hover:bg-red-50 hover:text-red-600"
                        aria-label={`근로자 ${w.display_name} 삭제`}
                        title="근로자 삭제"
                      >
                        <Trash2 size={14} />
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      )}
      </div>
    </div>
  );
}
