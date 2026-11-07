import { describe, expect, it } from "vitest";
import { nameCoreLength, oneCharHangulPart } from "../src/names";

// 서버 textnorm.single_hangul_part와 같은 판정인지(5차 검증 라운드 4-1: "민 팀장"·"민AB"·"Lee 민"이 등록됐다).
describe("oneCharHangulPart", () => {
  it.each(["민 팀장", "민 언니", "민 주방", "민-주방", "주방 민", "민AB", "민ab", "민 xy", "Lee 민", "Kim 민", "민씨", "민님", "민팀장"])(
    "%s의 한 글자 조각을 찾는다",
    (name) => {
      expect(nameCoreLength(name)).toBeGreaterThanOrEqual(2);
      expect(oneCharHangulPart(name)).toBe("민");
    },
  );

  it.each(["김 민지", "민지 김", "민 지호", "김민지", "김형", "민민", "Kim 민지", "김민지(주방)", "John Smith", "응우옌 반 안"])(
    "%s은(는) 받아 준다",
    (name) => {
      expect(oneCharHangulPart(name)).toBe("");
    },
  );
});

// 5차 검증 라운드 4-2: 직함 목록에 없던 낱말·호칭이 붙은 한 글자 이름이 등록됐다.
describe("oneCharHangulPart (라운드 4-2)", () => {
  it.each(["민 파트장", "민 바리스타", "민 인턴", "민 캐셔", "민 점원", "민 신입", "민 조리사", "민 아르바이트", "민 반장님",
    "민 주니어", "민 홀서빙", "민쌤"])("%s의 한 글자 조각을 찾는다", (name) => {
    expect(oneCharHangulPart(name)).toBe("민");
  });

  it.each(["민 새벽", "민형", "김 새벽", "박 지원"])("%s은(는) 받아 준다(서버가 한 글자 조각을 따로 가린다)", (name) => {
    expect(oneCharHangulPart(name)).toBe("");
  });
});
