import { useEffect, useId, useRef, type ReactNode } from "react";

import "./fox-brand.css";

const paths = {
  home: <path d="M4 11 12 4l8 7v9h-5v-6H9v6H4z" />,
  layers: <><path d="m12 3 9 5-9 5-9-5z" /><path d="m3 12.5 9 5 9-5" /><path d="m3 17 9 5 9-5" /></>,
  briefcase: <><rect x="3" y="7" width="18" height="13" rx="2" /><path d="M8 7V4h8v3M3 13h18" /></>,
  history: <><path d="M4 5v5h5" /><path d="M4.6 10a8 8 0 1 1-.4 4" /><path d="M12 8v4.5l3 2" /></>,
  globe: <><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c5 5.4 5 12.6 0 18M12 3c-5 5.4-5 12.6 0 18" /></>,
  user: <><circle cx="12" cy="8" r="4" /><path d="M4 21c.6-4.6 3.4-7 8-7s7.4 2.4 8 7" /></>,
  lock: <><rect x="5" y="11" width="14" height="10" rx="2" /><path d="M8 11V7a4 4 0 0 1 8 0v4" /></>,
  eye: <><path d="M2 12c2.5-4.7 5.8-7 10-7s7.5 2.3 10 7c-2.5 4.7-5.8 7-10 7s-7.5-2.3-10-7z" /><circle cx="12" cy="12" r="3" /></>,
  eyeOff: <><path d="M2 12c2.5-4.7 5.8-7 10-7s7.5 2.3 10 7c-2.5 4.7-5.8 7-10 7s-7.5-2.3-10-7z" /><path d="m4 4 16 16" /></>,
  search: <><circle cx="11" cy="11" r="7" /><path d="m16 16 5 5" /></>,
  upload: <path d="M12 16V4M7 9l5-5 5 5M4 15v5h16v-5" />,
  download: <path d="M12 4v12M7 11l5 5 5-5M4 16v4h16v-4" />,
  info: <><circle cx="12" cy="12" r="9" /><path d="M12 11v5.500M12 7.500v.1" /></>,
  warning: <path d="M12 3 2 20.500h20zM12 10v5M12 17.800v.1" />,
  chart: <path d="M5 20v-6M12 20V9M19 20V4" />,
  chip: <><rect x="6" y="6" width="12" height="12" rx="2" /><path d="M10 10h4v4h-4zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4" /></>,
  clock: <><circle cx="12" cy="12" r="9" /><path d="M12 7v5.500l3.5 2" /></>,
  play: <path d="M7 4.500v15l12-7.500z" />,
  pause: <path d="M8 5v14M16 5v14" />,
  check: <path d="m4.5 12.5 5 5 10-11" />,
  close: <path d="m6 6 12 12M18 6 6 18" />,
  ban: <><circle cx="12" cy="12" r="9" /><path d="m6 6 12 12" /></>,
  shield: <><path d="M12 3 4.5 6v6c0 4.5 3 7.5 7.5 9 4.5-1.5 7.5-4.5 7.5-9V6z" /><path d="m8.5 12 2.5 2.5 4.5-5" /></>,
  scale: <path d="M12 4v16M7 20h10M4 7h16M4 7l-2.5 7h5zM20 7l-2.5 7h5z" />,
  wallet: <><path d="M18 7V4H5a2 2 0 0 0 0 4h15v12H5a2 2 0 0 1-2-2V6" /><path d="M20 12h-4a2 2 0 0 0 0 4h4" /></>,
  file: <path d="M6 3h8l5 5v13H6zM14 3v5h5M9 13h7M9 17h5" />,
  database: <><ellipse cx="12" cy="5.5" rx="7.5" ry="2.5" /><path d="M4.5 5.500v13c0 1.4 3.4 2.5 7.5 2.500s7.5-1.1 7.5-2.500v-13M4.5 12c0 1.4 3.4 2.5 7.5 2.500s7.5-1.1 7.5-2.5" /></>,
  server: <><rect x="3" y="4" width="18" height="7" rx="2" /><rect x="3" y="13" width="18" height="7" rx="2" /><path d="M7 7.500h.1M7 16.500h.1" /></>,
  link: <path d="M10 14a4 4 0 0 0 6 .4l3-3a4 4 0 0 0-5.6-5.600L12 7M14 10a4 4 0 0 0-6-.4l-3 3a4 4 0 0 0 5.6 5.600L12 17" />,
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  filter: <path d="M4 7h9M17 7h3M4 17h3M11 17h9M13 5v4M7 15v4" />,
  arrow: <path d="M4 12h16M14 6l6 6-6 6" />,
  refresh: <path d="M20 5v5h-5M4 19v-5h5M5.5 9a7.5 7.5 0 0 1 13-1.500L20 10M4 14l1.5 2.500a7.5 7.5 0 0 0 13-1.5" />,
  plus: <path d="M12 5v14M5 12h14" />,
  inbox: <path d="M3 13 6 5h12l3 8v6H3zM3 13h5l1.5 3h5L16 13h5" />,
  activity: <path d="M2 12h4l3-8 5 16 3-8h5" />,
} satisfies Record<string, ReactNode>;

export type IconName = keyof typeof paths;

/** Decorative line icon; always paired with visible text or an accessible name on its parent. */
export function Icon({ name, className = "" }: { name: IconName; className?: string }) {
  return (
    <svg
      className={"fx-icon" + (className ? " " + className : "")} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"
    >{paths[name]}</svg>
  );
}

export function FoxMark({ className = "fx-brand-mark" }: { className?: string }) {
  const eyeMask = useId();
  const markRef = useRef<SVGSVGElement>(null);
  const pupilsRef = useRef<SVGGElement>(null);

  useEffect(() => {
    const mark = markRef.current;
    const pupils = pupilsRef.current;
    if (!mark || !pupils) return;

    const reducedMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    let frame = 0;
    let pointerX = 0;
    let pointerY = 0;

    const followPointer = (event: PointerEvent) => {
      if (event.pointerType === "touch" || reducedMotion?.matches) return;
      pointerX = event.clientX;
      pointerY = event.clientY;
      if (!frame) {
        frame = window.requestAnimationFrame(() => {
          frame = 0;
          const box = mark.getBoundingClientRect();
          if (!box.width || !box.height) return;
          const x = pointerX - (box.left + box.width / 2);
          const y = pointerY - (box.top + box.height / 2);
          const distance = Math.max(120, Math.hypot(x, y));
          pupils.style.transform = `translate(${2.8 * x / distance}px, ${2.25 * y / distance}px)`;
        });
      }
    };

    const resetGaze = () => {
      if (frame) window.cancelAnimationFrame(frame);
      frame = 0;
      pupils.style.removeProperty("transform");
    };

    window.addEventListener("pointermove", followPointer, { passive: true });
    document.documentElement.addEventListener("pointerleave", resetGaze);
    window.addEventListener("blur", resetGaze);
    reducedMotion?.addEventListener("change", resetGaze);
    return () => {
      window.removeEventListener("pointermove", followPointer);
      document.documentElement.removeEventListener("pointerleave", resetGaze);
      window.removeEventListener("blur", resetGaze);
      reducedMotion?.removeEventListener("change", resetGaze);
      resetGaze();
    };
  }, []);

  return (
    <svg ref={markRef} className={className} viewBox="0 0 64 64" aria-hidden="true" focusable="false">
      <defs>
        <clipPath id={eyeMask}>
          <path d="m16 27 13 7-4 4-8-3zM48 27l-13 7 4 4 8-3z" />
        </clipPath>
      </defs>
      <g className="fx-fox-head">
        <path d="M4 4 25 15h14L60 4l-6 32-22 24L10 36z" fill="#ff7a35" />
        <path d="M4 4 25 15l7 13L10 36zM60 4 39 15l-7 13 22 8z" fill="#f2621d" />
        <path d="M10 36 24 31l8 9 8-9 14 5-22 24z" fill="#ffe7d3" />
        <path d="m16 27 13 7-4 4-8-3zM48 27l-13 7 4 4 8-3zM27 48h10l-5 6z" fill="#11151d" />
        <g clipPath={`url(#${eyeMask})`}>
          <g ref={pupilsRef} className="fx-fox-pupils">
            <ellipse cx="22" cy="33" rx="2.55" ry="1.85" fill="#ffe7d3" />
            <ellipse cx="42" cy="33" rx="2.55" ry="1.85" fill="#ffe7d3" />
            <ellipse cx="22" cy="33" rx=".75" ry="1.2" fill="#11151d" />
            <ellipse cx="42" cy="33" rx=".75" ry="1.2" fill="#11151d" />
          </g>
        </g>
      </g>
    </svg>
  );
}
/** Neutral drawing: the API has no product images, so no vendor artwork is implied. */
export function GpuArt({ className = "" }: { className?: string }) {
  return (
    <svg className={"fx-gpu-art" + (className ? " " + className : "")} viewBox="0 0 120 80" fill="none" aria-hidden="true" focusable="false">
      <path d="M8 12v58M8 16h100a6 6 0 0 1 6 6v34a6 6 0 0 1-6 6H8" stroke="#8b96aa" strokeWidth="3" />
      <rect x="14" y="21" width="94" height="36" rx="4" fill="#1b2331" stroke="#ff7a35" strokeWidth="1.5" />
      {[38, 84].map((x) => (
        <g key={x} stroke="#aeb8c9" strokeWidth="1.8">
          <circle cx={x} cy="39" r="14" fill="#0d121b" />
          <circle cx={x} cy="39" r="3.5" fill="#ff7a35" stroke="none" />
          <path d={`M${x} 35c-1-5 2-8 6-9M${x + 4} 39c5-1 8 2 9 6M${x} 43c1 5-2 8-6 9M${x - 4} 39c-5 1-8-2-9-6`} />
        </g>
      ))}
      <path d="M26 62v8h44v-8" stroke="#ff7a35" strokeWidth="3" />
    </svg>
  );
}
