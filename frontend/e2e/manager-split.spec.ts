import { test, expect, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

// 검토 화면의 단계 나누기 흐름(한 단계 = 그림 하나). 실제 브라우저에서:
//   AI가 자동으로 나눈 단계 표시 → 여러 동작 단계의 나누기 힌트 → 초안 고쳐 확정 → 순서·그림·초점 →
//   게시·배정 → 근로자 화면에 힌트가 보이지 않음.
// 백엔드는 띄우지 않고 page.route로 상태를 가진 목을 둔다(worker-a11y.spec.ts와 같은 방식). 실제 백엔드 경로
// (저장·순서 재부여·그림·음성·근로자 응답에서 제안 빼기)는 backend/tests/test_step_split.py가 확인한다.

const PNG_1X1 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
  "base64",
);
const CORS = {
  "access-control-allow-origin": "*",
  "access-control-allow-headers": "*",
  "access-control-allow-methods": "GET,POST,PATCH,DELETE,OPTIONS",
};

type MockStep = Record<string, unknown> & { id: string; order: number; sentence: string };
const SOURCE = "상자를 접어서 분리수거함에 넣으세요";

function step(id: string, order: number, sentence: string, extra: Record<string, unknown> = {}): MockStep {
  return {
    id, order, sentence, action_type: "move",
    symbol_url: `http://e2e-api.invalid/media/symbols/${id}.png`,
    symbol_source: "aac", needs_fallback: false,
    tts_audio_url: null, split_suggestion: null, split_reason: null,
    ...extra,
  };
}

async function mockBackend(page: Page) {
  const state = {
    task: {
      id: "task-1", title: "택배 상자 정리", status: "draft",
      steps: [
        step("a1", 1, "상자를 접으세요", { split_reason: "auto_split", split_source: SOURCE }),
        step("a2", 2, "상자를 분리수거함에 넣으세요", { split_reason: "auto_split", split_source: SOURCE }),
        step("m1", 3, "송장을 붙이고 바코드를 찍어 주세요", {
          split_reason: "multi_action", split_suggestion: ["송장을 붙이세요", "바코드를 찍어 주세요"],
        }),
      ] as MockStep[],
    },
    splitBodies: [] as unknown[],
  };
  await page.route("https://cdn.jsdelivr.net/**", (route) => route.abort());
  await page.route("http://e2e-api.invalid/**", async (route: Route) => {
    const req = route.request();
    const url = new URL(req.url());
    const method = req.method();
    if (method === "OPTIONS") return route.fulfill({ status: 204, headers: CORS });
    const json = (body: unknown) =>
      route.fulfill({ status: 200, headers: { ...CORS, "content-type": "application/json" }, body: JSON.stringify(body) });
    if (url.pathname.startsWith("/media/")) {
      return route.fulfill({ status: 200, headers: { ...CORS, "content-type": "image/png" }, body: PNG_1X1 });
    }
    if (url.pathname === "/api/workers" && method === "GET") {
      return json([{ id: "w1", display_name: "김근로", access_code: "123456", access_code_hint: "56",
                     access_code_length: 6 }]);
    }
    if (url.pathname === "/api/tasks" && method === "POST") return json(state.task);
    const split = url.pathname.match(/^\/api\/tasks\/task-1\/steps\/([^/]+)\/split$/);
    if (split && method === "POST") {
      const body = req.postDataJSON() as { sentences: string[] };
      state.splitBodies.push(body);
      const at = state.task.steps.findIndex((s) => s.id === split[1]);
      const fresh = body.sentences.map((t, i) => step(`n${i + 1}`, 0, t));
      const steps = [...state.task.steps.slice(0, at), ...fresh, ...state.task.steps.slice(at + 1)];
      state.task = { ...state.task, steps: steps.map((s, i) => ({ ...s, order: i + 1 })) };
      return json(state.task);
    }
    const unsplit = url.pathname.match(/^\/api\/tasks\/task-1\/steps\/([^/]+)\/unsplit$/);
    if (unsplit && method === "POST") {
      const run = state.task.steps.filter((s) => s.split_source === SOURCE);
      const at = state.task.steps.indexOf(run[0]);
      const merged = step("r1", 0, SOURCE, {
        split_reason: "multi_action", split_suggestion: run.map((s) => s.sentence),
      });
      const steps = [...state.task.steps.slice(0, at), merged, ...state.task.steps.slice(at + run.length)];
      state.task = { ...state.task, steps: steps.map((s, i) => ({ ...s, order: i + 1 })) };
      return json(state.task);
    }
    const patch = url.pathname.match(/^\/api\/tasks\/task-1\/steps\/([^/]+)$/);
    if (patch && method === "PATCH") {
      const body = req.postDataJSON() as { dismiss_split?: boolean };
      state.task = {
        ...state.task,
        steps: state.task.steps.map((s) =>
          s.id === patch[1] && body.dismiss_split ? { ...s, split_reason: null, split_suggestion: null } : s),
      };
      return json(state.task.steps.find((s) => s.id === patch[1]));
    }
    if (url.pathname === "/api/tasks/task-1/publish" && method === "POST") {
      state.task = { ...state.task, status: "published" };
      return json(state.task);
    }
    if (url.pathname === "/api/tasks/task-1/assignments" && method === "POST") {
      return json([{ id: "asg-1", task_id: "task-1", worker_id: "w1", status: "assigned" }]);
    }
    // 근로자 화면: 목이 제안 필드를 그대로 실어 보내도(백엔드는 빼지만) 근로자 화면은 힌트를 그리지 않아야 한다.
    if (url.pathname === "/api/worker/me/today") {
      return json([{ assignment_id: "asg-1", task_id: "task-1", task_title: state.task.title, steps: state.task.steps }]);
    }
    if (url.pathname === "/api/worker/me/history") return json([]);
    if (url.pathname === "/api/performance-logs") return json({ ok: true });
    return route.fulfill({ status: 599, headers: CORS, body: `unmocked ${method} ${url.pathname}` });
  });
  return state;
}

// 보이는 버튼마다 누름 영역이 24×24px 이상인지 본다(WCAG 2.5.8 Target Size Minimum).
async function expectTargetSize(page: Page, selector: string) {
  const boxes = await page.locator(selector).evaluateAll((els) =>
    els.map((el) => {
      const r = el.getBoundingClientRect();
      return { name: el.getAttribute("aria-label") ?? el.textContent, w: r.width, h: r.height };
    }));
  expect(boxes.length).toBeGreaterThan(0);
  for (const b of boxes) {
    expect(b.h, `${b.name} 높이`).toBeGreaterThanOrEqual(24);
    expect(b.w, `${b.name} 너비`).toBeGreaterThanOrEqual(24);
  }
}

async function loginAs(page: Page, role: "employer" | "worker") {
  await page.evaluate((r) => {
    localStorage.setItem("jobcard_token", `e2e-${r}-token`);
    localStorage.setItem("jobcard_role", r);
    localStorage.setItem("jobcard_name", r === "employer" ? "테스트사장" : "김근로");
  }, role);
}

test("검토 화면: 자동 분할 표시 → 나누기 확정 → 게시 → 근로자 화면에는 힌트 없음", async ({ page }) => {
  const state = await mockBackend(page);
  await page.goto("/");
  await loginAs(page, "employer");
  await page.goto("/manager");

  await page.getByRole("textbox").first().fill("상자를 접어서 분리수거함에 넣으세요. 송장을 붙이고 바코드를 찍어 주세요.");
  await page.getByRole("button", { name: "단계로 나누기" }).click();

  // 1) AI가 나눈 단계에는 확인 표시, 여러 동작 단계에는 동작 수를 말하는 힌트
  await expect(page.getByTestId("auto-split-1")).toBeVisible();
  await expect(page.getByTestId("auto-split-2")).toBeVisible();
  await expect(page.getByText("이 단계에 동작이 2개 있어요. 나누면 그림이 더 정확해져요.")).toBeVisible();
  // 힌트·표시 버튼은 누름 영역 최소 24px(WCAG 2.5.8) 이상이다
  await expectTargetSize(page, '[data-testid="auto-split-1"] button, [data-testid="split-hint-3"] button');
  // AI가 나눈 문장을 확인하기 전에는 보낼 수 없다
  await expect(page.getByRole("button", { name: /게시하고/ })).toBeDisabled();
  await expect(page.getByText(/AI가 나눈 문장 2개를 확인해야 보낼 수 있어요/)).toBeVisible();

  // 2) 나눠 보기 → 첫 칸으로 초점, 초안을 고쳐 확정
  await page.getByRole("button", { name: "3단계 나눠 보기" }).click();
  const first = page.getByLabel("3단계 나눈 문장 1");
  await expect(first).toBeFocused();
  const hint = await new AxeBuilder({ page }).include('[data-testid="split-hint-3"]').analyze();
  expect(hint.violations.filter((v) => v.impact === "serious" || v.impact === "critical")).toEqual([]);
  await expectTargetSize(page, '[data-testid="split-hint-3"] button');
  await first.fill("송장을 상자 위에 붙이세요");
  await page.getByRole("button", { name: "3단계 이렇게 나누기" }).click();

  // 3) 순서 1..4, 새 단계마다 그림, 초점은 새 첫 단계 문장 칸
  await expect(page.getByLabel("4단계 문장")).toHaveValue("바코드를 찍어 주세요");
  await expect(page.getByLabel("3단계 문장")).toHaveValue("송장을 상자 위에 붙이세요");
  await expect(page.getByLabel("3단계 문장")).toBeFocused();
  expect(state.splitBodies).toEqual([{ sentences: ["송장을 상자 위에 붙이세요", "바코드를 찍어 주세요"] }]);
  await expect(page.getByRole("img", { name: "송장을 상자 위에 붙이세요" })).toBeVisible();
  await expect(page.getByRole("img", { name: "바코드를 찍어 주세요" })).toBeVisible();
  await expect(page.getByTestId("split-hint-3")).toHaveCount(0);

  // 4) AI가 나눈 문장 확인 → 표시가 사라지고 초점은 그 단계 문장 칸
  await page.getByRole("button", { name: "1단계 AI가 나눈 문장 확인" }).click();
  await expect(page.getByTestId("auto-split-1")).toHaveCount(0);
  await expect(page.getByLabel("1단계 문장")).toBeFocused();

  // 5) 남은 AI 문장도 확인해야 보내기가 풀린다 → 게시하고 보내기 → 게시 뒤에는 표시·힌트를 띄우지 않는다
  await expect(page.getByRole("button", { name: /게시하고/ })).toBeDisabled();
  await page.getByRole("button", { name: "2단계 AI가 나눈 문장 확인" }).click();
  await expect(page.getByRole("button", { name: /게시하고/ })).toBeEnabled();
  await page.getByRole("button", { name: /게시하고/ }).click();
  await expect(page.getByText(/님에게 보냈습니다/).first()).toBeVisible();
  await expect(page.getByTestId("auto-split-2")).toHaveCount(0);

  // 6) 근로자 화면: 첫 단계 문장이 보이고, 나누기 힌트·AI 표시 문구는 없다
  await loginAs(page, "worker");
  await page.goto("/worker");
  await expect(page.getByText("상자를 접으세요")).toBeVisible();
  await expect(page.getByText(/동작이 .*있어요|AI가 나눈 문장/)).toHaveCount(0);
});

test("검토 화면: AI가 나눈 단계를 원래 문장으로 되돌리면 한 단계와 나누기 초안이 남는다", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await loginAs(page, "employer");
  await page.goto("/manager");
  await page.getByRole("textbox").first().fill("상자를 접어서 분리수거함에 넣으세요. 송장을 붙이고 바코드를 찍어 주세요.");
  await page.getByRole("button", { name: "단계로 나누기" }).click();

  await expect(page.getByTestId("auto-split-2")).toContainText(`원래 문장: ${SOURCE}`);
  await page.getByRole("button", { name: "2단계 원래 문장으로 되돌리기" }).click();
  await expect(page.getByLabel("1단계 문장")).toHaveValue(SOURCE);
  await expect(page.getByLabel("1단계 문장")).toBeFocused();
  await expect(page.getByTestId("auto-split-1")).toHaveCount(0);
  await expect(page.getByTestId("split-hint-1")).toBeVisible();
  // 나눴던 문장이 초안으로 남아 다시 나눌 수 있다
  await page.getByRole("button", { name: "1단계 나눠 보기" }).click();
  await expect(page.getByLabel("1단계 나눈 문장 1")).toHaveValue("상자를 접으세요");
  await expect(page.getByLabel("1단계 나눈 문장 2")).toHaveValue("상자를 분리수거함에 넣으세요");
  // 취소하면 '나눠 보기'로 초점이 돌아온다
  await page.getByRole("button", { name: "1단계 나누기 취소" }).click();
  await expect(page.getByRole("button", { name: "1단계 나눠 보기" })).toBeFocused();
});
