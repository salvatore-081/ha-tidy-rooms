import { describe, expect, it } from "vitest";
import { fieldsForMode } from "../src/components/tr-program-editor";
import type { FormField } from "../src/types";

const schema: FormField[] = [
  "work_mode",
  "fan_speed",
  "water",
  "start",
  "end",
  "forced",
  "quiet_when_occupied",
].map((name) => ({ name }));
const kinds = { mop: ["mop", "mop_after_vacuum"], vacuum: ["vacuum", "mop_after_vacuum"] };
const names = (mode: unknown) => fieldsForMode(schema, mode, kinds).map((f) => f.name);

describe("fields of a pass by work mode", () => {
  it("hides the fan speed and the quiet option when the pass only mops", () => {
    expect(names("mop")).toEqual(["work_mode", "water", "start", "end", "forced"]);
  });

  it("hides the water when the pass only vacuums", () => {
    expect(names("vacuum")).not.toContain("water");
    expect(names("vacuum")).toContain("fan_speed");
  });

  it("keeps everything for a mode that does both, or no mode", () => {
    expect(names("mop_after_vacuum")).toEqual(schema.map((f) => f.name));
    expect(names(undefined)).toEqual(schema.map((f) => f.name));
    expect(fieldsForMode(schema, "mop", undefined)).toEqual(schema);
  });
});
