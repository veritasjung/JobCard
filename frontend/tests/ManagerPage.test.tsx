import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ManagerPage from "../src/pages/ManagerPage";

const createTask = vi.fn();
const uploadStepPhoto = vi.fn();
const removeStepPhoto = vi.fn();
const listWorkers = vi.fn();
const createWorker = vi.fn();
const publish = vi.fn();
const assign = vi.fn();
const splitStep = vi.fn();
const updateStep = vi.fn();
const unsplitStep = vi.fn();
// 자동 채택 못 한(needs_fallback=true) 단계는 마운트 시 후보를 조회한다 — 목이 없으면 깨진다.
const stepSymbolCandidates = vi.fn().mockResolvedValue({ step_id: "s1", reason: "no_candidate", candidates: [] });

vi.mock("../src/api", () => ({
  api: {
    createTask: (raw: string, ctx: unknown) => createTask(raw, ctx),
    uploadStepPhoto: (t: string, s: string, f: File) => uploadStepPhoto(t, s, f),
    removeStepPhoto: (t: string, s: string) => removeStepPhoto(t, s),
    stepSymbolCandidates: (t: string, s: string) => stepSymbolCandidates(t, s),
    listWorkers: () => listWorkers(),
    createWorker: (name: string, code?: string) => createWorker(name, code),
    publish: (id: string) => publish(id),
    assign: (id: string, workerIds: string[]) => assign(id, workerIds),
    updateStep: (t: string, s: string, patch: unknown) => updateStep(t, s, patch),
    splitStep: (t: string, s: string, sentences: string[]) => splitStep(t, s, sentences),
    unsplitStep: (t: string, s: string) => unsplitStep(t, s),
  },
}));

// 단계로 나누기 버튼은 직무 내용이 비어 있으면 비활성 상태다 — 모든 테스트가 이걸 거친다.
async function typeAndDecompose(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("직무 내용"), "상자를 옮겨주세요.");
  await user.click(screen.getByRole("button", { name: "단계로 나누기" }));
}

const baseStep = {
  id: "s1", order: 1, sentence: "상자를 옮기세요", action_type: "move",
  symbol_url: null as string | null, symbol_source: "fallback", needs_fallback: true,
  tts_audio_url: null as string | null,
};

beforeEach(() => {
  createTask.mockReset();
  uploadStepPhoto.mockReset();
  removeStepPhoto.mockReset();
  listWorkers.mockReset();
  publish.mockReset();
  assign.mockReset();
  splitStep.mockReset();
  updateStep.mockReset();
  unsplitStep.mockReset();
  createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [baseStep] });
  listWorkers.mockResolvedValue([]);
});

describe("ManagerPage 사진 업로드 (기능 5)", () => {
  it("단계에 사진을 올리면 uploadStepPhoto를 호출하고 상징이 사진으로 바뀐다", async () => {
    const user = userEvent.setup();
    uploadStepPhoto.mockResolvedValue({
      ...baseStep, symbol_url: "http://localhost:8000/api/photos/x.png",
      symbol_source: "photo", needs_fallback: false,
    });

    render(<ManagerPage />);
    await typeAndDecompose(user);
    // 단계가 렌더되면 '사진 올리기' 라벨이 보인다(문장은 input value라 텍스트로 안 잡힘).
    await screen.findByText("사진 올리기");

    const fileInput = screen.getByLabelText("1단계 사진 업로드") as HTMLInputElement;
    const file = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], "p.png", { type: "image/png" });
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => expect(uploadStepPhoto).toHaveBeenCalledWith("task-1", "s1", file));
    // 업로드 후 '사진 교체' + '되돌리기' 노출
    await screen.findByText("사진 교체");
    expect(screen.getByText("되돌리기")).toBeInTheDocument();
    expect(screen.getByText(/직접 올린 사진/)).toBeInTheDocument();
  });

  it("'되돌리기'를 누르면 removeStepPhoto를 호출한다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [{ ...baseStep, symbol_url: "http://localhost:8000/api/photos/x.png",
                symbol_source: "photo", needs_fallback: false }],
    });
    removeStepPhoto.mockResolvedValue({ ...baseStep });

    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByText("되돌리기");
    fireEvent.click(screen.getByText("되돌리기"));
    await waitFor(() => expect(removeStepPhoto).toHaveBeenCalledWith("task-1", "s1"));
  });
});

// ---------- 인라인 근로자 추가: 결과는 입력칸 바로 아래에 ----------

describe("ManagerPage — 인라인 근로자 추가", () => {
  it("추가 실패 오류가 화면 맨 위가 아니라 추가 입력칸 바로 아래에 뜬다", async () => {
    const user = userEvent.setup();
    createWorker.mockReset().mockRejectedValue(new Error("이미 사용 중인 접속 코드입니다. 다른 코드를 입력해 주세요."));
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.type(await screen.findByLabelText("새 근로자 이름"), "박알바");
    await user.type(screen.getByLabelText("새 근로자 접속 코드"), "1234");
    await user.click(screen.getByRole("button", { name: "+ 근로자 추가" }));

    const msgs = await screen.findAllByText(/이미 사용 중인 접속 코드/);
    expect(msgs).toHaveLength(1); // 위쪽 배너에는 띄우지 않는다
    const addButton = screen.getByRole("button", { name: "+ 근로자 추가" });
    // 버튼이 든 입력 줄 바로 다음 요소가 오류 문구다.
    expect(addButton.parentElement?.nextElementSibling).toBe(msgs[0]);
  });

  it("목록에는 전체 접속 코드가 보인다", async () => {
    const user = userEvent.setup();
    listWorkers.mockResolvedValue([
      { id: "w1", display_name: "김근로", access_code: "1234", access_code_hint: "34", access_code_length: 4 },
    ]);
    render(<ManagerPage />);
    await typeAndDecompose(user);
    expect(await screen.findByRole("checkbox", { name: /김근로 \(코드 1234\)/ })).toBeInTheDocument();
  });
});

// ---------- 근로자 여러 명에게 보내기(이번 세션에 추가된 기능) ----------

const workers = [
  { id: "w1", display_name: "김근로", access_code_hint: "11", access_code_length: 4 },
  { id: "w2", display_name: "박알바", access_code_hint: "22", access_code_length: 4 },
];

describe("ManagerPage — 근로자 여러 명에게 보내기", () => {
  beforeEach(() => {
    listWorkers.mockResolvedValue(workers);
    publish.mockResolvedValue({ id: "task-1", title: "직무", status: "published", steps: [baseStep] });
  });

  it("근로자를 여러 명 체크하면 보내기 버튼에 인원수가 표시된다", async () => {
    const user = userEvent.setup();
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ }); // 첫 근로자는 기본 선택됨

    await user.click(screen.getByRole("checkbox", { name: /박알바/ }));

    expect(screen.getByRole("button", { name: "게시하고 2명에게 보내기" })).toBeInTheDocument();
  });

  it("보내면 버튼 바로 아래에도 결과가 뜬다(상단 배너뿐 아니라)", async () => {
    const user = userEvent.setup();
    assign.mockResolvedValue([
      { id: "a1", task_id: "task-1", worker_id: "w1", status: "assigned" },
      { id: "a2", task_id: "task-1", worker_id: "w2", status: "assigned" },
    ]);
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("checkbox", { name: /박알바/ }));

    await user.click(screen.getByRole("button", { name: "게시하고 2명에게 보내기" }));

    const messages = await screen.findAllByText(/김근로, 박알바님에게 보냈습니다/);
    expect(messages.length).toBeGreaterThanOrEqual(2); // 상단 배너 + 버튼 아래 인라인
    expect(assign).toHaveBeenCalledWith("task-1", ["w1", "w2"]);
  });

  it("배정에 실패하면 실패 메시지가 남는다(자동으로 사라지지 않음)", async () => {
    const user = userEvent.setup();
    assign.mockRejectedValue(new Error("네트워크 오류"));
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ });

    await user.click(screen.getByRole("button", { name: /게시하고 보내기/ }));

    expect((await screen.findAllByText("네트워크 오류")).length).toBeGreaterThanOrEqual(1);
  });
});

describe("ManagerPage — 자동으로 고른 그림은 확인해야 보낼 수 있다", () => {
  const autoStep = {
    ...baseStep, symbol_url: "http://localhost:8000/api/aac/images/cafe/CAFE_012.webp",
    symbol_source: "LOCAL_AAC", needs_fallback: false,
  };

  beforeEach(() => {
    listWorkers.mockResolvedValue(workers);
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [autoStep] });
    publish.mockResolvedValue({ id: "task-1", title: "직무", status: "published", steps: [autoStep] });
    assign.mockResolvedValue([{ id: "a1", task_id: "task-1", worker_id: "w1", status: "assigned" }]);
  });

  it("확인 전에는 보내기 버튼이 막히고 안내가 뜬다", async () => {
    const user = userEvent.setup();
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ });

    expect(screen.getByRole("button", { name: /게시하고 보내기/ })).toBeDisabled();
    expect(screen.getByText(/자동으로 고른 그림 1장을 확인해야/)).toBeInTheDocument();
    expect(publish).not.toHaveBeenCalled();
  });

  it("그림을 확인하면 보낼 수 있다", async () => {
    const user = userEvent.setup();
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ });

    await user.click(screen.getByRole("button", { name: "1단계 그림 확인" }));
    expect(screen.getByText("✓ 확인함")).toBeInTheDocument();
    const send = screen.getByRole("button", { name: /게시하고 보내기/ });
    expect(send).toBeEnabled();
    await user.click(send);
    await waitFor(() => expect(assign).toHaveBeenCalledWith("task-1", ["w1"]));
  });

  it("그림 대신 사진을 올린 단계는 따로 확인하지 않아도 된다", async () => {
    const user = userEvent.setup();
    uploadStepPhoto.mockResolvedValue({
      ...autoStep, symbol_url: "http://localhost:8000/api/photos/x.png", symbol_source: "photo",
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ });

    const file = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], "p.png", { type: "image/png" });
    fireEvent.change(screen.getByLabelText("1단계 사진 업로드"), { target: { files: [file] } });
    await screen.findByText("사진 교체");
    expect(screen.getByRole("button", { name: /게시하고 보내기/ })).toBeEnabled();
  });
});

describe("ManagerPage — 단계로 나누기 전/후 레이아웃", () => {
  it("직무가 없을 땐 입력·검색이 전체 폭을 쓴다(오른쪽을 빈 채로 예약하지 않는다)", async () => {
    const { container } = render(<ManagerPage />);
    await screen.findByText("오늘 직무 입력");
    expect(container.innerHTML).not.toContain("lg:grid-cols-[380px_1fr]");
  });

  it("단계로 나눈 뒤에는 왼쪽 380px + 오른쪽 검토 2단으로 바뀐다", async () => {
    const user = userEvent.setup();
    const { container } = render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByText(/검토 · 수정/);
    expect(container.innerHTML).toContain("lg:grid-cols-[380px_1fr]");
  });
});

describe("ManagerPage — 근로자 특성 메모 대상", () => {
  it("맞춤 대상 근로자를 고르면 worker_id를 함께 보내고, 고르지 않으면 보내지 않는다", async () => {
    const user = userEvent.setup();
    listWorkers.mockResolvedValue([
      { id: "w1", display_name: "김근로", access_code_hint: "34", access_code_length: 6 },
    ]);
    render(<ManagerPage />);
    const select = await screen.findByLabelText("맞춤 대상 근로자");

    await typeAndDecompose(user);
    await waitFor(() => expect(createTask).toHaveBeenCalledTimes(1));
    expect(createTask.mock.calls[0][1]).toMatchObject({ worker_id: undefined });

    await user.selectOptions(select, "w1");
    await user.type(screen.getByLabelText("근로자 특성"), "그림 선호");
    await user.click(screen.getByRole("button", { name: "단계로 나누기" }));
    await waitFor(() => expect(createTask).toHaveBeenCalledTimes(2));
    expect(createTask.mock.calls[1][1]).toMatchObject({ worker_id: "w1", worker_note: "그림 선호" });
  });
});

describe("ManagerPage 나누기 힌트 (한 단계 = 그림 하나)", () => {
  const multi = {
    ...baseStep, id: "s2", order: 1, sentence: "출근하면 카드를 찍고 이름을 쓰세요",
    split_suggestion: ["출근하면 카드를 찍으세요", "이름을 쓰세요"], split_reason: "multi_action",
  };

  it("동작이 둘인 단계에 힌트를 띄우고, 확정 전에는 아무것도 바꾸지 않는다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [multi] });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    expect(await screen.findByText("이 단계에 동작이 2개 있어요. 나누면 그림이 더 정확해져요.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "1단계 나눠 보기" }));
    // 초안이 채워져 있고 고칠 수 있다
    const first = screen.getByLabelText("1단계 나눈 문장 1") as HTMLInputElement;
    const second = screen.getByLabelText("1단계 나눈 문장 2") as HTMLInputElement;
    // 키보드·화면 읽기 사용자를 위해 첫 칸으로 초점이 옮겨진다
    expect(first).toHaveFocus();
    expect(first.value).toBe("출근하면 카드를 찍으세요");
    expect(second.value).toBe("이름을 쓰세요");
    expect(splitStep).not.toHaveBeenCalled();
    expect(updateStep).not.toHaveBeenCalled();
  });

  it("고친 문장으로 '이렇게 나누기'를 누르면 splitStep으로 단계를 바꾼다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [multi] });
    splitStep.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [
        { ...baseStep, id: "n1", order: 1, sentence: "출근하면 출입 카드를 찍으세요" },
        { ...baseStep, id: "n2", order: 2, sentence: "이름을 쓰세요" },
      ],
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("button", { name: "1단계 나눠 보기" }));
    const first = screen.getByLabelText("1단계 나눈 문장 1");
    await user.clear(first);
    await user.type(first, "출근하면 출입 카드를 찍으세요");
    await user.click(screen.getByRole("button", { name: "1단계 이렇게 나누기" }));
    await waitFor(() => expect(splitStep).toHaveBeenCalledWith(
      "task-1", "s2", ["출근하면 출입 카드를 찍으세요", "이름을 쓰세요"]));
    expect(await screen.findByDisplayValue("출근하면 출입 카드를 찍으세요")).toBeInTheDocument();
    expect(screen.getByLabelText("2단계 문장")).toHaveValue("이름을 쓰세요");
    expect(screen.queryByText("이 단계에 동작이 2개 있어요. 나누면 그림이 더 정확해져요.")).not.toBeInTheDocument();
    // 힌트가 사라지면 새 첫 단계의 문장 칸으로 초점을 옮긴다
    await waitFor(() => expect(screen.getByLabelText("1단계 문장")).toHaveFocus());
  });

  it("초안이 없으면 동작 수를 단정하지 않고, 초안이 셋이면 3개라고 말한다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [
        { ...baseStep, id: "a", order: 1, sentence: "사과를 크기별로 나눠 바구니에 담으세요",
          split_suggestion: null, split_reason: "multi_action" },
        { ...baseStep, id: "b", order: 2, sentence: "차 문을 열고 매트를 꺼내 털어요",
          split_suggestion: ["차 문을 열어요", "매트를 꺼내요", "매트를 털어요"], split_reason: "multi_action" },
      ],
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    expect(await screen.findByText("이 단계에 동작이 여러 개 있는 것 같아요. 나누면 그림이 더 정확해질 수 있어요."))
      .toBeInTheDocument();
    expect(screen.getByText("이 단계에 동작이 3개 있어요. 나누면 그림이 더 정확해져요.")).toBeInTheDocument();
  });

  it("AI가 자동으로 나눈 단계에는 확인 표시를 띄우고, '확인했어요'는 표시만 지운다", async () => {
    const user = userEvent.setup();
    const auto = { ...baseStep, id: "s9", order: 1, sentence: "상자를 접으세요", split_reason: "auto_split" };
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [auto] });
    updateStep.mockResolvedValue({ ...auto, split_reason: null });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    expect(await screen.findByText("AI가 나눈 문장이에요 — 확인해 주세요.")).toBeInTheDocument();
    expect(screen.queryByTestId("split-hint-1")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "1단계 AI가 나눈 문장 확인" }));
    await waitFor(() => expect(updateStep).toHaveBeenCalledWith("task-1", "s9", { dismiss_split: true }));
    await waitFor(() => expect(screen.queryByTestId("auto-split-1")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByLabelText("1단계 문장")).toHaveFocus());
    expect(splitStep).not.toHaveBeenCalled();
  });

  it("부정 문장은 초안 없이 원래 문장과 빈 칸을 주고, 두 칸을 채워야 나눌 수 있다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [{ ...baseStep, id: "s3", sentence: "장갑을 벗지 말고 칼을 닦으세요",
                split_suggestion: null, split_reason: "negation" }],
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    expect(await screen.findByText(/'하지 말라'는 내용이 있어 자동으로 나누지 않았어요/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "1단계 나눠 보기" }));
    expect(screen.getByLabelText("1단계 나눈 문장 1")).toHaveValue("장갑을 벗지 말고 칼을 닦으세요");
    expect(screen.getByLabelText("1단계 나눈 문장 2")).toHaveValue("");
    expect(screen.getByRole("button", { name: "1단계 이렇게 나누기" })).toBeDisabled();
  });

  it("'그대로 둘게요'는 dismiss_split으로 힌트만 지운다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [multi] });
    updateStep.mockResolvedValue({ ...multi, split_suggestion: null, split_reason: null });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("button", { name: "1단계 그대로 두기" }));
    await waitFor(() => expect(updateStep).toHaveBeenCalledWith("task-1", "s2", { dismiss_split: true }));
    await waitFor(() => expect(screen.queryByTestId("split-hint-1")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getByLabelText("1단계 문장")).toHaveFocus());
    expect(splitStep).not.toHaveBeenCalled();
  });

  it("힌트가 없는 단계에는 아무것도 띄우지 않는다", async () => {
    const user = userEvent.setup();
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByText("사진 올리기");
    expect(screen.queryByTestId("split-hint-1")).not.toBeInTheDocument();
  });

  it("대상이 빠진 초안 칸에는 무엇을 하는지 적어 달라고 안내하고, 그 칸을 고치면 안내를 지운다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [{ ...baseStep, id: "g1", sentence: "영수증을 뽑아서 손님께 드리세요",
                split_suggestion: ["영수증을 뽑으세요", "손님께 드리세요"], split_gaps: [1],
                split_reason: "multi_action" }],
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("button", { name: "1단계 나눠 보기" }));
    const second = screen.getByLabelText("1단계 나눈 문장 2");
    expect(second).toHaveAccessibleDescription(/무엇을 하는지 적어 주세요/);
    expect(screen.getByLabelText("1단계 나눈 문장 1")).not.toHaveAccessibleDescription(/무엇을/);
    await user.clear(second);
    await user.type(second, "영수증을 손님께 드리세요");
    expect(screen.queryByText(/무엇을 하는지 적어 주세요/)).not.toBeInTheDocument();
  });

  it("취소하면 '나눠 보기' 버튼으로 초점이 돌아온다", async () => {
    const user = userEvent.setup();
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [multi] });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("button", { name: "1단계 나눠 보기" }));
    await user.click(screen.getByRole("button", { name: "1단계 나누기 취소" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "1단계 나눠 보기" })).toHaveFocus());
  });
});

describe("ManagerPage AI가 나눈 문장 확인", () => {
  const workers = [{ id: "w1", display_name: "김근로", access_code: "123456" }];
  const source = "상자를 접어서 분리수거함에 넣으세요";
  const a1 = { ...baseStep, id: "a1", order: 1, sentence: "상자를 접으세요", needs_fallback: false,
               split_reason: "auto_split", split_source: source };
  const a2 = { ...baseStep, id: "a2", order: 2, sentence: "상자를 분리수거함에 넣으세요", needs_fallback: false,
               split_reason: "auto_split", split_source: source };

  beforeEach(() => {
    listWorkers.mockResolvedValue(workers);
    createTask.mockResolvedValue({ id: "task-1", title: "직무", status: "draft", steps: [a1, a2] });
  });

  it("확인하지 않은 AI 문장이 있으면 보내기가 막히고, 모두 확인하면 풀린다", async () => {
    const user = userEvent.setup();
    updateStep.mockImplementation((_t: string, id: string) =>
      Promise.resolve({ ...(id === "a1" ? a1 : a2), split_reason: null }));
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await screen.findByRole("checkbox", { name: /김근로/ });
    expect(screen.getByRole("button", { name: /게시하고 보내기/ })).toBeDisabled();
    expect(screen.getByText(/AI가 나눈 문장 2개를 확인해야 보낼 수 있어요/)).toBeInTheDocument();
    expect(screen.getAllByText(`원래 문장: ${source}`)).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: "1단계 AI가 나눈 문장 확인" }));
    expect(await screen.findByText(/AI가 나눈 문장 1개를 확인해야/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /게시하고 보내기/ })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "2단계 AI가 나눈 문장 확인" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /게시하고 보내기/ })).toBeEnabled());
    expect(screen.queryByText(/AI가 나눈 문장 .개를 확인해야/)).not.toBeInTheDocument();
  });

  it("'원래 문장으로 되돌리기'는 unsplitStep으로 원문 한 단계와 나누기 초안을 받는다", async () => {
    const user = userEvent.setup();
    unsplitStep.mockResolvedValue({
      id: "task-1", title: "직무", status: "draft",
      steps: [{ ...baseStep, id: "r1", order: 1, sentence: source, needs_fallback: false,
                split_reason: "multi_action", split_suggestion: [a1.sentence, a2.sentence] }],
    });
    render(<ManagerPage />);
    await typeAndDecompose(user);
    await user.click(await screen.findByRole("button", { name: "2단계 원래 문장으로 되돌리기" }));
    await waitFor(() => expect(unsplitStep).toHaveBeenCalledWith("task-1", "a2"));
    expect(await screen.findByLabelText("1단계 문장")).toHaveValue(source);
    expect(screen.getByText("이 단계에 동작이 2개 있어요. 나누면 그림이 더 정확해져요.")).toBeInTheDocument();
    expect(screen.queryByTestId("auto-split-1")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText("1단계 문장")).toHaveFocus());
  });
});
