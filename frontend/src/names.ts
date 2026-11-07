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

// 이름 끝에 붙여 쓰는 호칭·직함·관계·부서 낱말. 서버 textnorm.DESCRIPTOR_WORDS와 같은 목록이다.
const DESCRIPTOR_WORDS = [
  "팀장", "과장", "대리", "부장", "사장", "실장", "주임", "차장", "이사", "상무", "전무", "소장", "계장", "반장", "조장",
  "점장", "원장", "대표", "기사", "매니저", "매니져", "사원", "직원", "알바", "선생", "선생님", "선배", "후배", "언니",
  "오빠", "누나", "형님", "누님", "이모", "삼촌", "고모", "막내", "첫째", "둘째", "셋째", "주방", "주방장", "셰프", "쉐프",
  "홀", "카운터", "계산대", "창고", "배달", "포장", "오전", "오후", "야간", "주말", "평일", "담당", "팀원", "씨", "님",
].sort((a, b) => b.length - a.length);
const HONORIFIC_1 = new Set(["씨", "님", "쌤"]);
const ALL_HANGUL = /^[가-힣]+$/u;

function nameTokens(name: string): string[] {
  const clean = name.normalize("NFC").trim();
  const outside = clean.replace(BRACKETED, " ");
  const src = (/[\p{L}]/u.test(outside) ? outside : clean).normalize("NFKC");
  const tokens: string[] = [];
  for (const chunk of src.split(/[^\p{L}]|\p{Lm}/u)) {
    let cur = "";
    let prevHangul: boolean | null = null;
    for (const ch of Array.from(chunk)) {
      const h = HANGUL.test(ch);
      if (cur && prevHangul !== h) {
        tokens.push(cur);
        cur = "";
      }
      cur += ch;
      prevHangul = h;
    }
    if (cur) tokens.push(cur);
  }
  return tokens;
}

// 이름에서 사람들이 따로 부를 '한 글자 한글 조각'(없으면 ""). 서버 textnorm.single_hangul_part와 같은 규칙이다
// (서버가 최종 판정한다 — 여기는 안내용).
// 왜: "민 팀장"·"민AB"·"Lee 민"은 핵심이 두 글자 이상이라 등록됐지만, 사람들이 부르는 "민"은 한 글자라 AI로 보낼 글에서
// 가릴 수 없었다(5차 검증 라운드 4-1). "김 민지"·"민지 김"·"응우옌 반 안"처럼 두 글자 이상 조각이 있는 이름은 받는다.
export function oneCharHangulPart(name: string): string {
  const parts: string[] = [];
  for (let t of nameTokens(name)) {
    if (ALL_HANGUL.test(t)) {
      if (DESCRIPTOR_WORDS.includes(t)) continue;
      const d = DESCRIPTOR_WORDS.find((w) => (w.length >= 2 || HONORIFIC_1.has(w)) && t.endsWith(w) && t.length > w.length);
      if (d) t = t.slice(0, t.length - d.length);
    }
    parts.push(t);
  }
  const singles = parts.filter((t) => ALL_HANGUL.test(t) && t.length === 1);
  if (singles.length === 0) return "";
  // 호칭·직함을 뗀 나머지에 두 글자 이상 한글 조각이 있으면 받는다("김 민지", "응우옌 반 안" — 한 글자 조각은 서버가
  // 따로 가린다).
  if (parts.some((t) => ALL_HANGUL.test(t) && t.length >= 2)) return "";
  return singles[0];
}

export const ONE_CHAR_PART_MESSAGE =
  "이름에 따로 부르는 한 글자 조각이 있어요(예: '민 팀장', '민AB', 'Lee 민'). 한 글자는 AI로 보낼 때 가릴 수 없어요. " +
  "성과 이름을 함께(예: 김민) 쓰고, 직함·부서·구별 표시는 메모에 적어 주세요.";
