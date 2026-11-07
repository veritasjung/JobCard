// 브라우저 음성합성(근로자 화면의 TTS 폴백)에 쓸 음성 고르기.
// 기기 안 음성(localService)이 있으면 그것을 고른다. 왜: 브라우저 기본 한국어 음성이 원격 음성(예: Chrome의 Google
// 음성)이면 문장이 기기 밖으로 나갈 수 있다(5차 검증 라운드 4-2 관찰). 기기 안 한국어 음성이 없으면 기본 음성으로 읽는다
// — 읽지 않으면 근로자가 지시를 들을 수 없다.
export function pickLocalKoreanVoice(voices: readonly SpeechSynthesisVoice[]): SpeechSynthesisVoice | null {
  const ko = voices.filter((v) => (v.lang || "").toLowerCase().replace("_", "-").startsWith("ko"));
  return ko.find((v) => v.localService) ?? null;
}
