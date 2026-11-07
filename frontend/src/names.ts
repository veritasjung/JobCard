// 근로자 이름의 '핵심' 길이. 서버 textnorm.name_core와 같은 규칙이다(서버가 최종 판정한다 — 여기는 안내용).
// 왜: 전체 길이만 세면 "민(주방)"·"민1"·"민 B"·"민."이 두 글자 검사를 통과했는데, 사람들이 부르는 "민"은 한 글자라
// AI로 보낼 글에서 가릴 수 없었다(5차 검증 라운드 3).
const BRACKETED = /[([{（［｛【〔「『<〈《][^)\]}）］｝】〕」』>〉》]*[)\]}）］｝】〕」』>〉》]?/gu;
const HANGUL = /[가-힣]/u;

// 삭제된 근로자 이름이 남은 직무 글 안내(근로자 관리 삭제 알림·직무 검토 배너가 같은 문구를 쓴다).
export const NAME_REVIEW_NOTICE = "직무 글에 삭제된 근로자 이름이 남아 있어 AI 기능이 꺼져 있습니다 — 고쳐 주세요";

export function nameCoreLength(name: string): number {
  const clean = name.normalize("NFC").trim();
  const outside = clean.replace(BRACKETED, " ");
  const src = /[\p{L}]/u.test(outside) ? outside : clean;
  let best = 0;
  // 글자(장음 부호 같은 수정 기호 글자 Lm 제외)만 덩어리로 모으고, 한글과 다른 글자가 바뀌는 곳에서 끊는다.
  for (const chunk of src.normalize("NFKC").split(/[^\p{L}]|\p{Lm}/u)) {
    let run = 0;
    let prevHangul: boolean | null = null;
    for (const ch of Array.from(chunk)) {
      const h = HANGUL.test(ch);
      run = prevHangul === null || prevHangul === h ? run + 1 : 1;
      prevHangul = h;
      best = Math.max(best, run);
    }
  }
  return best;
}
