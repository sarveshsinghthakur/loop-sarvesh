export default function Logo({ size = 40 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 512 512" fill="none" aria-label="LOOP logo">
      <defs>
        <linearGradient id="lg" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor="#ffffff" />
          <stop offset="100%" stopColor="#a0a0ff" />
        </linearGradient>
      </defs>
      <rect width="512" height="512" rx="120" fill="#0a0a0f" />
      <path
        d="M150 256c0-58 47-105 105-105s105 47 105 105-47 105-105 105-105-47-105-105zm-60 0c0 91 74 165 165 165s165-74 165-165S346 91 255 91 90 165 90 256z"
        stroke="url(#lg)"
        strokeWidth="34"
        fill="none"
      />
      <path
        d="M255 151c58 0 105 47 105 105"
        stroke="#0a0a0f"
        strokeWidth="46"
        fill="none"
      />
      <path
        d="M255 151c58 0 105 47 105 105"
        stroke="url(#lg)"
        strokeWidth="34"
        fill="none"
      />
      <path
        d="M392 120l10 26 26 10-26 10-10 26-10-26-26-10 26-10z"
        fill="#ffffff"
      />
    </svg>
  )
}