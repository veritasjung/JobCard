import { useEffect, useRef, useState } from "react";
import { Plus, Scissors, X } from "lucide-react";
import type { Step } from "../api";

/**
 * 한 단계에 동작이 둘 이상일 때의 나누기 힌트(검토 화면 전용).
 *
 * 한 단계에는 그림이 하나다. AI는 확실한 두 동작 문장만 자동으로 나누고, 나머지는 단계를 그대로 둔 채
 * 나누기 제안(split_suggestion · split_reason)을 붙인다. 사업주가 문장을 고쳐 "이렇게 나누기"를 눌러야만
 * 단계가 바뀐다 — 그 전에는 아무것도 바뀌지 않는다.
 * - multi_action: 초안 문장이 있으면 채워 두고, 없으면 원래 문장과 빈 칸을 준다.
 *   대상이 빠진 초안 칸(split_gaps, 예: "손님께 드리세요")에는 "무엇을 하는지 적어 주세요"를 띄운다.
 * - negation   : "~하지 말고"처럼 부정이 든 문장. 앞뒤를 떼면 뜻이 뒤집힐 수 있어 초안을 만들지 않았다.
 * 동작 수는 초안 칸 수로 말한다. 초안이 없으면(규칙이 확신하지 못함) "여러 개 있는 것 같아요"로 낮춰 말한다 —
 * 동작이 하나뿐인 문장에 힌트가 붙는 일도 있다.
 * 키보드·화면 읽기 사용자를 위해 "나눠 보기"를 누르면 첫 칸으로, "취소"를 누르면 "나눠 보기" 버튼으로 초점을 옮긴다.
 * 버튼은 WCAG 2.5.8 누름 영역 최소(24px) 이상이다.
 */
export default function SplitHint({
  step,
  busy,
  onSplit,
  onDismiss,
}: {
  step: Step;
  busy: boolean;
  onSplit: (sentences: string[]) => Promise<void>;
  onDismiss: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const hasDraft = !!step.split_suggestion && step.split_suggestion.length >= 2;
  const initial = hasDraft ? step.split_suggestion! : [step.sentence, ""];
  const gaps = new Set(hasDraft ? step.split_gaps ?? [] : []);
  const [drafts, setDrafts] = useState<string[]>(initial);
  // 칸을 빼면 번호가 밀리므로, 대상이 빠진 칸 표시는 처음 초안의 칸에만 붙이고 그 칸을 고치면 지운다.
  const [edited, setEdited] = useState<Set<number>>(new Set());
  const negation = step.split_reason === "negation";
  const filled = drafts.map((d) => d.trim()).filter(Boolean);
  const firstInput = useRef<HTMLInputElement | null>(null);
  const openButton = useRef<HTMLButtonElement | null>(null);
  const reopened = useRef(false);
  useEffect(() => {
    if (open) {
      firstInput.current?.focus();
    } else if (reopened.current) {
      // 취소로 편집 칸이 사라지면 초점이 body로 떨어진다 — "나눠 보기" 버튼으로 되돌린다.
      openButton.current?.focus();
    }
  }, [open]);
  const headline = hasDraft
    ? `이 단계에 동작이 ${step.split_suggestion!.length}개 있어요. 나누면 그림이 더 정확해져요.`
    : "이 단계에 동작이 여러 개 있는 것 같아요. 나누면 그림이 더 정확해질 수 있어요.";
  const btn = "inline-flex min-h-6 items-center gap-1 rounded px-2 py-1 text-[12px] font-medium";

  return (
    <div className="mt-2 rounded-lg border border-sky-200 bg-sky-50 p-2" data-testid={`split-hint-${step.order}`}>
      <p className="break-keep text-[12px] font-semibold text-sky-900">
        {headline}
      </p>
      {negation && (
        <p className="mt-0.5 break-keep text-[11px] text-sky-800">
          '하지 말라'는 내용이 있어 자동으로 나누지 않았어요. 뜻이 바뀌지 않게 직접 나눠 주세요.
        </p>
      )}
      {!open ? (
        <div className="mt-1.5 flex gap-2">
          <button type="button" ref={openButton} onClick={() => setOpen(true)}
                  aria-label={`${step.order}단계 나눠 보기`}
                  className={`${btn} bg-sky-700 text-white hover:bg-sky-800`}>
            <Scissors size={12} /> 나눠 보기
          </button>
          <button type="button" onClick={() => onDismiss()} disabled={busy}
                  aria-label={`${step.order}단계 그대로 두기`}
                  className={`${btn} border border-sky-300 bg-white text-sky-800 hover:bg-sky-100 disabled:opacity-50`}>
            그대로 둘게요
          </button>
        </div>
      ) : (
        <div className="mt-2 space-y-1.5">
          <p className="text-[11px] text-sky-800">
            한 칸에 동작 하나씩 적어 주세요. 칸마다 새 단계가 되고 그림과 음성을 새로 붙여요.
          </p>
          {drafts.map((d, i) => {
            const gap = gaps.has(i) && !edited.has(i) && i < initial.length;
            const noteId = `split-gap-${step.order}-${i}`;
            return (
              <div key={i}>
                <div className="flex items-center gap-1.5">
                  <span className="w-10 shrink-0 text-[11px] font-semibold text-sky-900">{step.order}-{i + 1}</span>
                  <input
                    ref={i === 0 ? firstInput : undefined}
                    className={`w-full rounded border bg-white px-2 py-1 text-sm ${gap ? "border-amber-500" : "border-sky-300"}`}
                    value={d}
                    aria-label={`${step.order}단계 나눈 문장 ${i + 1}`}
                    aria-describedby={gap ? noteId : undefined}
                    onChange={(e) => {
                      setDrafts((cur) => cur.map((x, j) => (j === i ? e.target.value : x)));
                      setEdited((cur) => new Set(cur).add(i));
                    }}
                  />
                  {drafts.length > 2 && (
                    <button type="button" aria-label={`${step.order}단계 나눈 문장 ${i + 1} 빼기`}
                            onClick={() => {
                              setDrafts((cur) => cur.filter((_, j) => j !== i));
                              // 뺀 칸 뒤 번호가 밀리므로 대상 표시는 모두 지운다(사업주가 이미 칸을 손봤다).
                              setEdited(new Set(initial.map((_, j) => j)));
                            }}
                            className="min-h-6 min-w-6 rounded p-1 text-slate-400 hover:bg-white hover:text-slate-600">
                      <X size={14} />
                    </button>
                  )}
                </div>
                {gap && (
                  <p id={noteId} className="ml-11 mt-0.5 break-keep text-[11px] font-medium text-amber-800">
                    무엇을 하는지 적어 주세요. (예: 물건 이름을 넣어 주세요)
                  </p>
                )}
              </div>
            );
          })}
          <div className="flex flex-wrap items-center gap-2 pt-0.5">
            {drafts.length < 5 && (
              <button type="button" onClick={() => setDrafts((cur) => [...cur, ""])}
                      className={`${btn} text-sky-800 hover:underline`}>
                <Plus size={12} /> 칸 추가
              </button>
            )}
            <button type="button"
                    disabled={busy || filled.length < 2}
                    onClick={() => onSplit(filled)}
                    aria-label={`${step.order}단계 이렇게 나누기`}
                    className={`${btn} bg-sky-700 font-semibold text-white hover:bg-sky-800 disabled:opacity-50`}>
              이렇게 나누기
            </button>
            <button type="button"
                    onClick={() => {
                      reopened.current = true;
                      setOpen(false);
                      setDrafts(initial);
                      setEdited(new Set());
                    }}
                    aria-label={`${step.order}단계 나누기 취소`}
                    className={`${btn} text-slate-600 hover:underline`}>
              취소
            </button>
            {filled.length < 2 && (
              <span className="text-[11px] text-sky-800">두 칸 이상 채워 주세요.</span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
