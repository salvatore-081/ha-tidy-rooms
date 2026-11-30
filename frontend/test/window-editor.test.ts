import { describe, expect, it } from "vitest";
import "../src/components/tr-window-editor";
import { clockValue, moveEdge } from "../src/components/tr-window-editor";
import { formatContext } from "../src/format";
import { localizer } from "../src/localize";
import { NOW, hass } from "./fixtures";

const ctx = formatContext(hass("it"), localizer("it"), NOW, "select.tatiana_work_mode");

describe("window edges", () => {
  it("snaps to a quarter of an hour and keeps the window a step wide", () => {
    expect(moveEdge(null, 720, "start", 547)).toEqual({ start: 540, end: 720 });
    expect(moveEdge(600, 720, "start", 800)).toEqual({ start: 705, end: 720 });
    expect(moveEdge(600, 720, "end", 500)).toEqual({ start: 600, end: 615 });
    expect(moveEdge(600, null, "end", 1322)).toEqual({ start: 600, end: 1320 });
  });

  it("drops an edge moved to its end of the day", () => {
    expect(moveEdge(600, 720, "start", -30)).toEqual({ start: null, end: 720 });
    expect(moveEdge(600, 720, "end", 1500)).toEqual({ start: 600, end: null });
  });

  it("writes times as the integration saves them", () => {
    expect(clockValue(0)).toBe("00:00:00");
    expect(clockValue(1350)).toBe("22:30:00");
  });
});

describe("window editor", () => {
  const mount = async (props: Record<string, unknown>) => {
    const el = document.createElement("tr-window-editor");
    Object.assign(el, { ctx, quietStart: "22:30:00", quietEnd: "08:00:00", ...props });
    document.body.appendChild(el);
    await (el as unknown as { updateComplete: Promise<boolean> }).updateComplete;
    return el;
  };

  it("shows the window, do not disturb and the time fields", async () => {
    const el = await mount({ start: "20:30:00", end: "22:00:00" });
    const root = el.shadowRoot!;
    expect(root.querySelectorAll(".quiet")).toHaveLength(2); // 00:00-08:00, 22:30-24:00
    const inputs = root.querySelectorAll("input");
    expect([...inputs].map((i) => i.value)).toEqual(["20:30", "22:00"]);
    const handles = root.querySelectorAll('[role="slider"]');
    expect(handles[1].getAttribute("aria-valuenow")).toBe("1320");
    // Each handle says which edge it is, with its icon and its time over it.
    expect(handles[0].getAttribute("aria-label")).toBe("Non prima delle");
    expect(handles[1].getAttribute("aria-label")).toBe("Scadenza · pulisce comunque");
    expect((handles[0].querySelector("ha-icon") as unknown as { icon: string }).icon).toBe(
      "mdi:play",
    );
    expect((handles[1].querySelector("ha-icon") as unknown as { icon: string }).icon).toBe(
      "mdi:alarm",
    );
    expect([...root.querySelectorAll(".tag")].map((e) => e.textContent)).toEqual([
      "20:30",
      "22:00",
    ]);
  });

  it("names a deadline that is not forced as skipped", async () => {
    const el = await mount({ start: "10:00:00", end: "12:30:00", forced: false });
    const end = el.shadowRoot!.querySelectorAll('[role="slider"]')[1];
    expect(end.getAttribute("aria-label")).toBe("Scadenza · altrimenti salta");
    expect((end.querySelector("ha-icon") as unknown as { icon: string }).icon).toBe(
      "mdi:skip-next",
    );
  });

  it("moves the deadline with the keyboard and clears it with End", async () => {
    const el = await mount({ start: "20:30:00", end: "22:00:00" });
    const events: Array<{ start?: string; end?: string }> = [];
    el.addEventListener("window-changed", (e) => events.push((e as CustomEvent).detail));
    const end = el.shadowRoot!.querySelectorAll('[role="slider"]')[1] as HTMLElement;
    end.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true }));
    end.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
    expect(events).toEqual([
      { start: "20:30:00", end: "21:45:00" },
      { start: "20:30:00", end: undefined },
    ]);
  });

  it("takes a typed time to the minute, and shows the server's error", async () => {
    const el = await mount({
      start: "20:30:00",
      end: "22:30:00",
      errors: { end: "deadline_in_dnd" },
    });
    const root = el.shadowRoot!;
    expect(root.textContent).toContain("non disturbare");
    const events: Array<{ end?: string }> = [];
    el.addEventListener("window-changed", (e) => events.push((e as CustomEvent).detail));
    const input = root.querySelectorAll("input")[1];
    input.value = "22:07";
    input.dispatchEvent(new Event("change"));
    expect(events[0].end).toBe("22:07:00");
  });
});
