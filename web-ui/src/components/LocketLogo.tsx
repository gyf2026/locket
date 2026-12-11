export function LocketLogo({ className = "h-7 w-7" }: { className?: string }) {
  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      viewBox="0 0 32 32"
      className={className}
      aria-hidden="true"
    >
      <circle cx="16" cy="16" r="14" fill="#246045" />
      <rect x="12" y="12" width="8" height="8" fill="#FFFFFF" />
    </svg>
  );
}
