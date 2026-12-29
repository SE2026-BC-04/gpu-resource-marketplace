import { cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FoxMark } from "./icons";

let frames: Map<number, FrameRequestCallback>;
let motion: EventTarget & { matches: boolean };

function movePointer(x: number, y: number, pointerType = "mouse") {
  const event = new MouseEvent("pointermove", { clientX: x, clientY: y });
  Object.defineProperty(event, "pointerType", { value: pointerType });
  window.dispatchEvent(event);
  for (const [id, callback] of frames) {
    frames.delete(id);
    callback(0);
  }
}

beforeEach(() => {
  frames = new Map();
  motion = Object.assign(new EventTarget(), { matches: false });
  vi.stubGlobal("matchMedia", () => motion);
  let nextFrame = 0;
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    frames.set(++nextFrame, callback);
    return nextFrame;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 64, 64));
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("Foxism logo", () => {
  it("tracks the pointer and uses separate eye masks in the login and sidebar marks", () => {
    const { container, unmount } = render(<><FoxMark /><FoxMark className="fx-login-mark" /></>);
    const masks = [...container.querySelectorAll("clipPath")];
    const pupils = [...container.querySelectorAll<SVGGElement>(".fx-fox-pupils")];
    expect(masks).toHaveLength(2);
    expect(pupils).toHaveLength(2);
    expect(masks[0].id).not.toBe(masks[1].id);

    movePointer(152, 32);
    for (const pair of pupils) expect(pair.style.transform).toBe("translate(2.8px, 0px)");
    movePointer(-88, 32);
    for (const pair of pupils) expect(pair.style.transform).toBe("translate(-2.8px, 0px)");

    unmount();
    expect(pupils.every(pair => pair.style.transform === "")).toBe(true);
    const move = new MouseEvent("pointermove", { clientX: 200, clientY: 32 });
    window.dispatchEvent(move);
    expect(frames.size).toBe(0);
  });

  it("centers the eyes when the cursor leaves and respects reduced motion", () => {
    const { container } = render(<FoxMark />);
    const pupils = container.querySelector<SVGGElement>(".fx-fox-pupils")!;
    movePointer(32, 152);
    expect(pupils.style.transform).toBe("translate(0px, 2.25px)");
    document.documentElement.dispatchEvent(new Event("pointerleave"));
    expect(pupils.style.transform).toBe("");
    movePointer(152, 32, "touch");
    expect(pupils.style.transform).toBe("");
    movePointer(152, 32);
    motion.matches = true;
    motion.dispatchEvent(new Event("change"));
    expect(pupils.style.transform).toBe("");
    movePointer(240, 32);
    expect(pupils.style.transform).toBe("");
  });
});