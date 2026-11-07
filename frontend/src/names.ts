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
// 이 목록은 '등록 거절 안내'에만 쓴다 — 서버는 목록과 상관없이 한 음절 한글 조각을 모두 가린다(5차 검증 라운드 4-2:
// "민 파트장"·"민 인턴"·"민 바리스타"가 목록에 없어 등록되고 "민"이 가려지지 않았다).
const DESCRIPTOR_SET = new Set([
  "팀장", "과장", "대리", "부장", "사장", "실장", "주임", "차장", "이사", "상무", "전무", "소장", "계장", "반장", "조장",
  "점장", "원장", "대표", "기사", "매니저", "매니져", "사원", "직원", "알바", "선생", "선생님", "선배", "후배", "언니",
  "오빠", "누나", "형님", "누님", "이모", "삼촌", "고모", "막내", "첫째", "둘째", "셋째", "주방", "주방장", "셰프", "쉐프",
  "홀", "카운터", "계산대", "창고", "배달", "포장", "오전", "오후", "야간", "주말", "평일", "담당", "팀원", "씨", "님",
  "파트장", "파트너", "파트타이머", "파트타임", "바리스타", "인턴", "캐셔", "점원", "신입", "신입생", "수습", "조리사",
  "조리원", "아르바이트", "아르바이터", "알바생", "주니어", "시니어", "홀서빙", "서빙", "부매니저", "부점장",
  "정직원", "계약직", "일용직", "실습생", "교육생", "훈련생", "보조", "주방보조", "홀보조", "설거지", "미화", "경비",
  "배송", "크루", "스태프", "스텝", "리더", "캡틴", "멤버", "동생", "친구", "아저씨", "아줌마", "여사", "학생",
  "대학생", "관리자", "책임자", "담당자", "월수금", "화목", "주간", "오전조", "오후조", "야간조", "주말조",
]);
const HONORIFIC_1 = new Set(["씨", "님", "쌤"]);
const STRIP_WORDS = [...DESCRIPTOR_SET, ...HONORIFIC_1]
  .filter((w) => w.length >= 2 || HONORIFIC_1.has(w))
  .sort((a, b) => b.length - a.length);
// 성 + 이름 예외에서 '이름'으로 보지 않는 두 글자 낱말(서버 _NOT_GIVEN_WORDS).
const NOT_GIVEN = new Set(["하하", "호호", "히히", "작은", "키큰", "안경", "꼬마", "아기", "애기", "새벽"]);
// 한 글자 성(서버 SURNAMES_1).
const SURNAMES_1 = new Set(Array.from(
  "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진나지엄채원천방공현함변염여추" +
  "도소석선설마길연위표명기반라왕금옥육인맹제모탁국어은편용예경봉사부가복태목형피두감음빈동온호범좌팽승간상시갈단견당",
));
// 두 덩어리 이름의 세 글자 이상 덩어리가 이 글자로 끝나면 직함·신분 낱말로 본다(서버 _TITLE_ENDINGS).
const TITLE_ENDINGS = new Set(Array.from("장사원생트타터어빙님머금너저프"));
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

function stripTitle(t: string): string {
  const d = STRIP_WORDS.find((w) => t.endsWith(w) && t.length > w.length);
  return d ? t.slice(0, t.length - d.length) : t;
}

function calledParts(name: string): string[] {
  const parts: string[] = [];
  for (let t of nameTokens(name)) {
    if (ALL_HANGUL.test(t)) {
      if (DESCRIPTOR_SET.has(t) || DESCRIPTOR_SET.has(stripTitle(t))) continue;
      t = stripTitle(t);
    }
    parts.push(t);
  }
  return parts;
}

const isSingle = (t: string) => ALL_HANGUL.test(t) && t.length === 1;

// 로마자로 쓴 한국 성(서버 textnorm.ROMAN_SURNAMES). "Lee 민"처럼 로마자 성 + 한 글자 한글 이름은 "민"으로 부르므로
// '한글 성 + 라틴 이름' 예외에서 뺀다.
const ROMAN_SURNAMES = new Set([
  "kim", "gim", "lee", "yi", "rhee", "ri", "rii", "park", "pak", "bak", "bark", "choi", "choe", "chey", "jung", "jeong",
  "chung", "cheong", "kang", "gang", "cho", "jo", "joe", "yoon", "yun", "youn", "jang", "chang", "lim", "im", "rim",
  "han", "oh", "o", "seo", "suh", "so", "shin", "sin", "kwon", "gwon", "hwang", "ahn", "an", "song", "ryu", "yoo", "yu",
  "you", "jeon", "jun", "chun", "hong", "ko", "go", "koh", "moon", "mun", "yang", "son", "sohn", "bae", "pae", "baek",
  "paik", "back", "heo", "hur", "huh", "nam", "shim", "sim", "noh", "no", "roh", "ha", "kwak", "gwak", "sung", "seong",
  "cha", "joo", "ju", "woo", "wu", "koo", "gu", "ku", "min", "jin", "chin", "na", "ra", "ji", "chae", "won", "cheon",
  "bang", "kong", "gong", "hyun", "hyeon",
]);
const LATIN_WORD = /^\p{Script=Latin}+$/u;

// '한글 한 글자 성 + 라틴 이름'의 이름 자리("김 Anna"의 Anna). 서버 textnorm._latin_given_like와 같다:
// 세 글자 이상, 로마자 성이 아님, 세 글자 이하 대문자 꼬리표("AB")가 아님(5차 검증 라운드 5-1 — "김 Anna"가 거절됐다).
function latinGivenLike(t: string): boolean {
  if (!LATIN_WORD.test(t)) return false;
  if (t === t.toUpperCase() && t.length <= 3) return false;
  const f = t.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
  return f.length >= 3 && !ROMAN_SURNAMES.has(f);
}

function surnameException(parts: string[]): boolean {
  const singles = parts.filter(isSingle);
  if (singles.length !== 1 || parts.length !== 2) return false;
  const other = parts.find((t) => !isSingle(t)) ?? "";
  const hangulGiven = ALL_HANGUL.test(other) && other.length === 2 && !DESCRIPTOR_SET.has(other) && !NOT_GIVEN.has(other);
  return SURNAMES_1.has(singles[0]) && (hangulGiven || latinGivenLike(other));
}

function namedPart(t: string, nParts: number): boolean {
  if (!ALL_HANGUL.test(t) || t.length < 2 || DESCRIPTOR_SET.has(t)) return false;
  if (t.length === 2 || nParts >= 3) return true;
  return !TITLE_ENDINGS.has(t[t.length - 1]);
}

// 이름에서 사람들이 따로 부를 '한 글자 한글 조각'(없으면 ""). 서버 textnorm.single_hangul_part와 같은 규칙이다
// (서버가 최종 판정한다 — 여기는 안내용).
// 왜: "민 팀장"·"민AB"·"Lee 민"·"민 파트장"·"민쌤"은 핵심이 두 글자 이상이라 등록됐지만, 사람들이 부르는 "민"은 한
// 글자라 AI로 보낼 글에서 가리기 어렵다(5차 검증 라운드 4-1·4-2). "김 민지"·"민지 김"·"응우옌 반 안"처럼 이름 덩어리가
// 따로 있는 이름은 받는다.
export function oneCharHangulPart(name: string): string {
  const parts = calledParts(name);
  if (surnameException(parts)) return "";
  const singles = parts.filter(isSingle);
  if (singles.length === 0) return "";
  if (parts.some((t) => namedPart(t, parts.length))) return "";
  return singles[0];
}

export const ONE_CHAR_PART_MESSAGE =
  "이름에 따로 부르는 한 글자 조각이 있어요(예: '민 팀장', '민 파트장', '민AB', 'Lee 민'). 한 글자는 AI로 보낼 때 가릴 수 없어요. " +
  "성과 이름을 붙여(예: 김민·김민지) 쓰고, 직함·부서·구별 표시는 메모에 적어 주세요.";
