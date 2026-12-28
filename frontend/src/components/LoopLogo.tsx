import { useId } from "react";

/** LOOP logo mark: colourful squircle badge with the rainbow infinity ribbon. */
export function LoopLogo({ size = 42, className }: { size?: number; className?: string }) {
  const uid = useId().replace(/:/g, "");
  const bg = `loop-bg-${uid}`;
  const ribbon = `loop-ribbon-${uid}`;
  const glow = `loop-glow-${uid}`;
  const star = `loop-star-${uid}`;
  const infinity =
    "M256 276 C232 242 208 210 170 210 C118 210 96 242 96 276 C96 310 118 342 170 342 C208 342 232 310 256 276 C280 242 304 210 342 210 C394 210 416 242 416 276 C416 310 394 342 342 342 C304 342 280 310 256 276 Z";
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 512 512"
      role="img"
      aria-label="LOOP"
      xmlns="http://www.w3.org/2000/svg"
    >
      <defs>
        <linearGradient id={bg} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#7c3aed" />
          <stop offset="0.35" stopColor="#2563eb" />
          <stop offset="0.68" stopColor="#06b6d4" />
          <stop offset="1" stopColor="#ec4899" />
        </linearGradient>
        <linearGradient id={ribbon} x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#ffe066" />
          <stop offset="0.25" stopColor="#ff8fab" />
          <stop offset="0.5" stopColor="#c084fc" />
          <stop offset="0.75" stopColor="#67e8f9" />
          <stop offset="1" stopColor="#86efac" />
        </linearGradient>
        <linearGradient id={glow} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#ffffff" stopOpacity="0.85" />
          <stop offset="1" stopColor="#ffffff" stopOpacity="0.15" />
        </linearGradient>
        <radialGradient id={star} cx="0.5" cy="0.35" r="0.75">
          <stop offset="0" stopColor="#fffdf2" />
          <stop offset="1" stopColor="#ffd166" />
        </radialGradient>
      </defs>
      <rect x="42" y="42" width="428" height="428" rx="116" fill={`url(#${bg})`} stroke="#ffffff" strokeOpacity="0.35" strokeWidth="3" />
      <rect x="60" y="60" width="392" height="212" rx="98" fill={`url(#${glow})`} opacity="0.22" />
      <path d={infinity} fill="none" stroke="#1b1035" strokeWidth="48" opacity="0.45" transform="translate(0 10)" />
      <path d={infinity} fill="none" stroke={`url(#${ribbon})`} strokeWidth="40" strokeLinecap="round" strokeLinejoin="round" />
      <path
        d="M170 342 C208 342 232 310 256 276 C280 242 304 210 342 210"
        fill="none"
        stroke="#ffffff"
        strokeOpacity="0.5"
        strokeWidth="10"
        strokeLinecap="round"
      />
      <path
        d="M398 100 C401 128 409 136 438 139 C409 142 401 150 398 178 C395 150 387 142 358 139 C387 136 395 128 398 100 Z"
        fill={`url(#${star})`}
      />
    </svg>
  );
}
