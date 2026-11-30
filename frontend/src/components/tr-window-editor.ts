// The window of a pass on a 24-hour bar: drag "not before" and the deadline,
// or type them in the browser's time fields. Do not disturb and the other
// passes are drawn on the same bar, so a deadline inside quiet hours shows.

import { element } from "../define";
import { LitElement, css, html, nothing } from "lit";
import { property, query } from "lit/decorators.js";
import { type FormatContext, clockMinutes, formatClock } from "../format";
import { quietRanges } from "./tr-timeline";

const DAY = 24 * 60;
/** Dragging snaps to a quarter of an hour; the time fields go to the minute. */
export const STEP = 15;
const pct = (minutes: number) => `${(minutes / DAY) * 100}%`;

export type Edge = "start" | "end";

/**
 * The icon of each edge, on its handle and next to its field: "not before"
 * starts the window; the deadline is an alarm when the pass is cleaned
 * anyway then (forced), a skip when it is dropped.
 */
export const edgeIcon = (edge: Edge, forced: boolean): string =>
  edge === "start" ? "mdi:play" : forced ? "mdi:alarm" : "mdi:skip-next";

/** Near its end of the bar a time label turns inward, so it stays on the bar. */
const MARGIN = 120;

/** "HH:MM:00" for minutes since midnight. */
export const clockValue = (minutes: number): string =>
  `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}:00`;

/**
 * The window after moving one edge to `minutes` (snapped, kept in the day and
 * at least one step wide). An edge moved to its end of the day goes away:
 * "not before" at 00:00 means none, a deadline at 24:00 means none.
 */
export const moveEdge = (
  start: number | null,
  end: number | null,
  edge: Edge,
  minutes: number,
  step = STEP,
): { start: number | null; end: number | null } => {
  const snapped = Math.round(minutes / step) * step;
  if (edge === "start") {
    const max = (end ?? DAY) - step;
    const value = Math.min(Math.max(snapped, 0), max);
    return { start: value <= 0 ? null : value, end };
  }
  const min = (start ?? 0) + step;
  const value = Math.max(Math.min(snapped, DAY), min);
  return { start, end: value >= DAY ? null : value };
};

@element("tr-window-editor")
export class TrWindowEditor extends LitElement {
  @property({ attribute: false }) ctx!: FormatContext;
  /** "HH:MM:SS" or empty. */
  @property({ attribute: false }) start: string | undefined;
  @property({ attribute: false }) end: string | undefined;
  @property({ attribute: false }) quietStart: string | null = null;
  @property({ attribute: false }) quietEnd: string | null = null;
  /** Windows of the other passes, in minutes, drawn faintly. */
  @property({ attribute: false }) others: Array<[number, number]> = [];
  /** Error codes by field ("start", "end"), from saving. */
  @property({ attribute: false }) errors: Record<string, string> = {};
  @property({ type: Boolean, reflect: true }) disabled = false;
  /** The pass is cleaned at its deadline even if the room is occupied. */
  @property({ type: Boolean }) forced = true;

  @query(".track") private _track!: HTMLElement;
  private _dragging: Edge | null = null;

  static styles = css`
    :host {
      display: block;
      margin-bottom: 12px;
    }
    .track {
      position: relative;
      height: 28px;
      margin: 24px 12px 0;
      border-radius: 6px;
      background: color-mix(in srgb, var(--primary-text-color, #212121) 6%, transparent);
      touch-action: none;
      cursor: pointer;
    }
    :host([disabled]) .track {
      cursor: default;
      opacity: 0.6;
    }
    .quiet {
      position: absolute;
      top: 0;
      bottom: 0;
      background: repeating-linear-gradient(
        135deg,
        color-mix(in srgb, var(--primary-text-color, #212121) 14%, transparent) 0 3px,
        transparent 3px 7px
      );
    }
    .other {
      position: absolute;
      top: 22px;
      height: 3px;
      border-radius: 2px;
      background: color-mix(in srgb, var(--primary-text-color, #212121) 25%, transparent);
    }
    .window {
      position: absolute;
      top: 6px;
      height: 12px;
      border-radius: 6px;
      background: color-mix(in srgb, var(--primary-color, #03a9f4) 40%, transparent);
    }
    .handle {
      position: absolute;
      top: 0;
      width: 24px;
      height: 24px;
      margin-left: -12px;
      border-radius: 50%;
      box-sizing: border-box;
      display: flex;
      align-items: center;
      justify-content: center;
      background: var(--primary-color, #03a9f4);
      color: var(--text-primary-color, #fff);
      border: 2px solid var(--card-background-color, #fff);
      box-shadow: 0 1px 3px rgb(0 0 0 / 30%);
      cursor: grab;
      touch-action: none;
    }
    .handle ha-icon {
      --mdc-icon-size: 14px;
      pointer-events: none;
    }
    .handle.unset {
      background: var(--card-background-color, #fff);
      color: var(--primary-color, #03a9f4);
      border: 2px dashed var(--primary-color, #03a9f4);
    }
    .tag {
      position: absolute;
      top: -20px;
      font-size: 0.75rem;
      font-weight: 500;
      white-space: nowrap;
      color: var(--primary-text-color, #212121);
      pointer-events: none;
    }
    .tag.left {
      transform: translateX(calc(-100% + 8px));
    }
    .tag.right {
      transform: translateX(-8px);
    }
    .tag.invalid {
      color: var(--error-color, #db4437);
    }
    label .name {
      display: flex;
      align-items: center;
      gap: 4px;
    }
    label .name ha-icon {
      --mdc-icon-size: 16px;
      color: var(--primary-color, #03a9f4);
    }
    .handle.invalid {
      background: var(--error-color, #db4437);
    }
    .handle:focus-visible {
      outline: 2px solid var(--primary-color, #03a9f4);
      outline-offset: 2px;
    }
    .hours {
      position: relative;
      height: 16px;
      margin: 2px 12px 0;
      font-size: 0.75rem;
      color: var(--secondary-text-color, #727272);
    }
    .hours span {
      position: absolute;
      transform: translateX(-50%);
    }
    .fields {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 24px;
      margin-top: 8px;
    }
    label {
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 0.9rem;
    }
    .row {
      display: flex;
      align-items: center;
      gap: 4px;
    }
    input {
      font: inherit;
      padding: 6px 8px;
      border-radius: 4px;
      border: 1px solid var(--divider-color, #c4c4c4);
      background: var(--card-background-color, #fff);
      color: var(--primary-text-color, #212121);
      color-scheme: light dark;
    }
    button {
      border: none;
      background: none;
      padding: 4px;
      color: var(--secondary-text-color, #727272);
      cursor: pointer;
      border-radius: 50%;
      line-height: 0;
    }
    button ha-icon {
      --mdc-icon-size: 18px;
    }
    .note {
      margin: 6px 0 0;
      font-size: 0.85rem;
      color: var(--secondary-text-color, #727272);
    }
    .note.error {
      color: var(--error-color, #db4437);
    }
  `;

  private get _start() {
    return clockMinutes(this.start);
  }

  private get _end() {
    return clockMinutes(this.end);
  }

  render() {
    const start = this._start;
    const end = this._end;
    const from = start ?? 0;
    const to = end ?? DAY;
    return html`
      <div class="track" @pointerdown=${this._trackDown}>
        ${quietRanges(this.quietStart, this.quietEnd).map(
          ([a, b]) => html`<div class="quiet" style="left:${pct(a)};width:${pct(b - a)}"></div>`,
        )}
        ${this.others.map(
          ([a, b]) => html`<div class="other" style="left:${pct(a)};width:${pct(b - a)}"></div>`,
        )}
        <div class="window" style="left:${pct(from)};width:${pct(to - from)}"></div>
        ${this._tag("start", start)} ${this._tag("end", end)}
        ${this._handle("start", from, start === null)} ${this._handle("end", to, end === null)}
      </div>
      <div class="hours" aria-hidden="true">
        ${[0, 6, 12, 18, 24].map(
          (h) =>
            html`<span style="left:${pct(h * 60)}"
              >${h === 24 ? "24" : formatClock(clockValue(h * 60), this.ctx).replace(/:00$/, "")}</span
            >`,
        )}
      </div>
      <div class="fields">${this._field("start", start)} ${this._field("end", end)}</div>
      ${this._note("start", start)} ${this._note("end", end)}
    `;
  }

  /** What an edge does: the deadline says whether the pass is cleaned anyway or skipped. */
  private _name(edge: Edge): string {
    const { t } = this.ctx;
    if (edge === "start") return t("field.start");
    return t(this.forced ? "window.end_forced" : "window.end_skipped");
  }

  /**
   * The time over a handle: "not before" to the left of it, the deadline to
   * the right, so the two never overlap (turned inward near the ends).
   */
  private _tag(edge: Edge, minutes: number | null) {
    if (minutes === null) return nothing;
    const left = edge === "start" ? minutes >= MARGIN : minutes > DAY - MARGIN;
    return html`<span
      class="tag ${left ? "left" : "right"} ${this.errors[edge] ? "invalid" : ""}"
      style="left:${pct(minutes)}"
      aria-hidden="true"
      >${formatClock(clockValue(minutes), this.ctx)}</span
    >`;
  }

  private _handle(edge: Edge, at: number, unset: boolean) {
    const { t } = this.ctx;
    const value = edge === "start" ? this.start : this.end;
    const text = unset
      ? t(edge === "start" ? "window.no_start" : "window.no_end")
      : formatClock(value, this.ctx);
    return html`<div
      class="handle ${unset ? "unset" : ""} ${this.errors[edge] ? "invalid" : ""}"
      style="left:${pct(at)}"
      role="slider"
      tabindex=${this.disabled ? -1 : 0}
      aria-label=${this._name(edge)}
      aria-valuemin="0"
      aria-valuemax=${DAY}
      aria-valuenow=${at}
      aria-valuetext=${text}
      aria-disabled=${this.disabled ? "true" : "false"}
      title="${this._name(edge)}: ${text}"
      @pointerdown=${(ev: PointerEvent) => this._handleDown(ev, edge)}
      @keydown=${(ev: KeyboardEvent) => this._key(ev, edge)}
    >
      <ha-icon .icon=${edgeIcon(edge, this.forced)}></ha-icon>
    </div>`;
  }

  private _field(edge: Edge, minutes: number | null) {
    const { t } = this.ctx;
    return html`<label>
      <span class="name"
        ><ha-icon .icon=${edgeIcon(edge, this.forced)}></ha-icon>${this._name(edge)}</span
      >
      <span class="row">
        <input
          type="time"
          step="60"
          .value=${minutes === null ? "" : clockValue(minutes).slice(0, 5)}
          ?disabled=${this.disabled}
          @change=${(ev: Event) => this._typed(edge, (ev.target as HTMLInputElement).value)}
        />
        ${
          minutes === null
            ? nothing
            : html`<button
                type="button"
                ?disabled=${this.disabled}
                aria-label=${t("window.clear", { field: t(`field.${edge}`) })}
                title=${t("window.clear", { field: t(`field.${edge}`) })}
                @click=${() => this._set(edge, null)}
              >
                <ha-icon icon="mdi:close"></ha-icon>
              </button>`
        }
      </span>
    </label>`;
  }

  /** Under the fields, a whole line each: the server's error, or what an empty edge means. */
  private _note(edge: Edge, minutes: number | null) {
    const { t } = this.ctx;
    const error = this.errors[edge];
    if (error) return html`<p class="note error">${t(`field.${edge}`)}: ${t(`error.${error}`)}</p>`;
    if (minutes === null)
      return html`<p class="note">
        ${t(`field.${edge}`)}: ${t(edge === "start" ? "window.no_start" : "window.no_end")}
      </p>`;
    return nothing;
  }

  private _emit(start: number | null, end: number | null) {
    this.dispatchEvent(
      new CustomEvent("window-changed", {
        detail: {
          start: start === null ? undefined : clockValue(start),
          end: end === null ? undefined : clockValue(end),
        },
      }),
    );
  }

  private _set(edge: Edge, minutes: number | null) {
    if (edge === "start") this._emit(minutes, this._end);
    else this._emit(this._start, minutes);
  }

  /** A time typed in a field: to the minute, kept as typed (the server checks the order). */
  private _typed(edge: Edge, value: string) {
    this._set(edge, value ? clockMinutes(value) : null);
  }

  private _move(edge: Edge, minutes: number) {
    const next = moveEdge(this._start, this._end, edge, minutes);
    if (next.start !== this._start || next.end !== this._end) this._emit(next.start, next.end);
  }

  private _minutesAt(clientX: number): number {
    const rect = this._track.getBoundingClientRect();
    return ((clientX - rect.left) / rect.width) * DAY;
  }

  private _handleDown(ev: PointerEvent, edge: Edge) {
    if (this.disabled) return;
    ev.stopPropagation();
    ev.preventDefault();
    this._startDrag(ev, edge);
  }

  /** A press on the bar moves the nearer edge there. */
  private _trackDown(ev: PointerEvent) {
    if (this.disabled) return;
    const at = this._minutesAt(ev.clientX);
    const edge: Edge =
      Math.abs(at - (this._start ?? 0)) <= Math.abs(at - (this._end ?? DAY)) ? "start" : "end";
    this._move(edge, at);
    this._startDrag(ev, edge);
  }

  private _startDrag(ev: PointerEvent, edge: Edge) {
    this._dragging = edge;
    const target = ev.currentTarget as HTMLElement;
    target.setPointerCapture?.(ev.pointerId);
    const move = (e: PointerEvent) => {
      if (this._dragging) this._move(this._dragging, this._minutesAt(e.clientX));
    };
    const up = () => {
      this._dragging = null;
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", up);
      target.removeEventListener("pointercancel", up);
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", up);
    target.addEventListener("pointercancel", up);
  }

  private _key(ev: KeyboardEvent, edge: Edge) {
    if (this.disabled) return;
    const current = edge === "start" ? (this._start ?? 0) : (this._end ?? DAY);
    const steps: Record<string, number> = {
      ArrowLeft: -STEP,
      ArrowDown: -STEP,
      ArrowRight: STEP,
      ArrowUp: STEP,
      PageDown: -60,
      PageUp: 60,
    };
    if (ev.key in steps) this._move(edge, current + steps[ev.key]);
    else if (ev.key === "Home" || ev.key === "End") this._set(edge, null);
    else return;
    ev.preventDefault();
  }
}
