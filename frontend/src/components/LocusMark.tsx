export function LocusMark({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      {/* Precision orbital guide arc */}
      <path
        d="M11.2 5.4A7.6 7.6 0 0 1 18.6 12.8"
        stroke="currentColor"
        strokeOpacity="0.28"
        strokeWidth="1.5"
        strokeLinecap="round"
      />
      {/* Architectural L-coordinate frame */}
      <path
        d="M7.2 5.2V14.8C7.2 16.46 8.54 17.8 10.2 17.8H18.2"
        stroke="currentColor"
        strokeWidth="2.05"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* Focal cobalt coordinate node */}
      <circle cx="15.8" cy="8.2" r="2.25" fill="var(--brand)" />
    </svg>
  );
}
