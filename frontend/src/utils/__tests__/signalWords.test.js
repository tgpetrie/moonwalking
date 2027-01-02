import { describe, expect, it } from "vitest";
import { TOP_BAND_WORDS, liveLabelWords, readLabelWords } from "../signalWords.js";

describe("words for stored labels", () => {
  it("calls the top of both scales extended and unproven", () => {
    expect(TOP_BAND_WORDS).toBe("Extended, unproven");
    expect(readLabelWords("CONTINUATION FAVORED")).toBe(TOP_BAND_WORDS);
    expect(liveLabelWords("Leading")).toBe(TOP_BAND_WORDS);
  });

  it("leaves every other label, and a missing one, as it is", () => {
    for (const label of ["BREAKDOWN CONFIRMED", "REVERSAL RISK RISING", "", null, undefined]) {
      expect(readLabelWords(label)).toBe(label);
    }
    for (const label of ["Strong", "Developing", "Insufficient evidence", "", null, undefined]) {
      expect(liveLabelWords(label)).toBe(label);
    }
  });
});
