import { Sparkles } from "lucide-react";
import type { Step } from "../api";

/**
 * AI가 자동으로 나눈 단계 표시(검토 화면 전용, split_reason === "auto_split").
 *
 * 자동 분할은 원문의 앞 절 끝말을 지시형으로 바꿔 쓴다("상자를 접어서 넣으세요" → "상자를 접으세요" /
 * "상자를 넣으세요"). 맞는 문장이어도 사업주가 쓴 말과 다르고, 근로자에게는 틀린 문장이 틀린 그림보다 해롭다.
 * 그래서 확인하거나 문장을 고치기 전에는 보내기를 막는다(ManagerPage의 보내기 버튼). 문장을 고치거나
 * "확인했어요"를 누르면 표시가 사라진다(서버가 split_reason을 비운다).
 * 원래 문장이 남아 있으면(split_source) "원래 문장으로 되돌리기"로 함께 나뉜 단계들을 원문 한 단계로 되돌린다 —
 * 나눴던 문장은 나누기 초안으로 남아 고쳐서 다시 나눌 수 있다.
 * 버튼은 WCAG 2.5.8 누름 영역 최소(24px) 이상이다.
 */
export default function AutoSplitNote({
  step,
  busy,
  onConfirm,
  onUndo,
}: {
  step: Step;
  busy: boolean;
  onConfirm: () => Promise<void>;
  onUndo?: () => Promise<void>;
}) {
  const btn = "min-h-6 rounded border border-violet-300 bg-white px-2 py-1 text-[12px] font-medium text-violet-800 "
    + "hover:bg-violet-100 disabled:opacity-50";
  return (
    <div className="mt-2 rounded-lg border border-violet-200 bg-violet-50 px-2 py-1.5"
         data-testid={`auto-split-${step.order}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Sparkles size={12} className="shrink-0 text-violet-700" aria-hidden="true" />
        <p className="break-keep text-[12px] font-semibold text-violet-900">
          AI가 나눈 문장이에요 — 확인해 주세요.
        </p>
        <button type="button" onClick={() => onConfirm()} disabled={busy}
                aria-label={`${step.order}단계 AI가 나눈 문장 확인`} className={btn}>
          확인했어요
        </button>
        {onUndo && step.split_source && (
          <button type="button" onClick={() => onUndo()} disabled={busy}
                  aria-label={`${step.order}단계 원래 문장으로 되돌리기`} className={btn}>
            원래 문장으로 되돌리기
          </button>
        )}
      </div>
      {step.split_source && (
        <p className="mt-1 break-keep text-[11px] text-violet-800">원래 문장: {step.split_source}</p>
      )}
    </div>
  );
}
