import { useCallback, useEffect, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";

const STORAGE_KEY = "offthehook.layout";

/** A pane size that survives reloads. Values are clamped by the Splitter that drives them. */
export function useStoredSize(name: string, initial: number): [number, (size: number) => void, () => void] {
  const [size, setSize] = useState(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}")[name];
      return typeof saved === "number" && Number.isFinite(saved) ? saved : initial;
    } catch { return initial; }
  });

  useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "{}");
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...saved, [name]: size }));
    } catch { /* The layout still works for this page without storage. */ }
  }, [name, size]);

  const reset = useCallback(() => setSize(initial), [initial]);
  return [size, setSize, reset];
}

interface Props {
  /** "vertical" is a vertical bar that resizes widths; "horizontal" is a horizontal bar that resizes heights. */
  orientation: "vertical" | "horizontal";
  label: string;
  value: number;
  min: number;
  max: number;
  /** Set when growing the pane means dragging toward the start of the axis (right-hand or bottom panes). */
  invert?: boolean;
  onChange: (value: number) => void;
  onReset: () => void;
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

export function Splitter({ orientation, label, value, min, max, invert = false, onChange, onReset }: Props) {
  const [dragging, setDragging] = useState(false);
  const vertical = orientation === "vertical";
  const direction = invert ? -1 : 1;

  function start(event: PointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    const target = event.currentTarget;
    const origin = vertical ? event.clientX : event.clientY;
    const initial = value;
    target.setPointerCapture(event.pointerId);
    setDragging(true);
    document.body.dataset.resizing = orientation;

    const move = (moveEvent: globalThis.PointerEvent) => {
      const position = vertical ? moveEvent.clientX : moveEvent.clientY;
      onChange(clamp(initial + (position - origin) * direction, min, max));
    };
    const stop = () => {
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", stop);
      target.removeEventListener("pointercancel", stop);
      setDragging(false);
      delete document.body.dataset.resizing;
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", stop);
    target.addEventListener("pointercancel", stop);
  }

  function key(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 48 : 16;
    const grow = vertical ? (invert ? "ArrowLeft" : "ArrowRight") : (invert ? "ArrowUp" : "ArrowDown");
    const shrink = vertical ? (invert ? "ArrowRight" : "ArrowLeft") : (invert ? "ArrowDown" : "ArrowUp");
    if (event.key === grow) onChange(clamp(value + step, min, max));
    else if (event.key === shrink) onChange(clamp(value - step, min, max));
    else if (event.key === "Home") onChange(min);
    else if (event.key === "End") onChange(max);
    else if (event.key === "Enter") onReset();
    else return;
    event.preventDefault();
  }

  return (
    <div
      className={`splitter ${orientation}${dragging ? " dragging" : ""}`}
      role="separator"
      aria-orientation={orientation}
      aria-label={label}
      aria-valuemin={min}
      aria-valuemax={max}
      aria-valuenow={Math.round(value)}
      tabIndex={0}
      title="Drag to resize. Double-click to reset."
      onPointerDown={start}
      onDoubleClick={onReset}
      onKeyDown={key}
    ><span className="splitter-grip" aria-hidden="true" /></div>
  );
}
