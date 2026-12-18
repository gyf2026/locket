import { useState } from "react";
import { useI18n } from "../i18n";

type Pose = "rest" | "work" | "search" | "think" | "saved" | "read";

// Separate pivots keep the eyes, ears and paws attached as the head tilts.
export function Squirrel({ pose = "rest", busy = false }: { pose?: Pose; busy?: boolean }) {
  return (
    <svg aria-hidden="true" className="lk-squirrel" data-pose={pose} data-busy={busy}
      viewBox="0 0 116 112" fill="#e57732" stroke="#913e1b" strokeWidth="2.6" strokeLinejoin="round" strokeLinecap="round">
      <g className="sq-tail">
        <path fill="#d96123" d="M59 95C97 112 116 83 100 58C121 36 105 13 86 20C69 26 68 48 79 63Q89 80 59 80Z"/>
        <path fill="none" d="M100 58C84 71 75 44 92 43Q101 43 98 51"/>
      </g>
      <path d="M23 63C-9 110 38 107 48 104C88 112 95 87 72 62Z"/>
      <ellipse cx="47" cy="87" rx="23" ry="18" fill="#fff1d3" stroke="none"/>
      <path d="M14 102Q19 90 30 97L34 105Q15 108 14 102ZM80 102Q75 90 64 97L60 105Q79 108 80 102Z"/>
      <g className="sq-head">
        <g className="sq-ear">
          <path d="M19 34Q13 20 23 10Q29 6 38 20Z"/>
          <path fill="#ffb578" stroke="none" d="M23 27Q21 18 25 15L32 23Z"/>
        </g>
        <path d="M56 21Q66 4 72 11Q79 20 74 35Z"/>
        <path fill="#ffb578" stroke="none" d="M62 22L69 15Q73 19 70 28Z"/>
        <path d="M16 35Q24 17 47 17T78 35C102 62 77 72 47 72S-8 62 16 35Z"/>
        <path fill="#fff0d1" stroke="none" d="M11 49Q19 32 36 39Q47 45 58 39Q75 32 83 49C91 67 61 70.6 47 70.6S3 67 11 49"/>
        <g fill="#ffb381" stroke="none">
          <ellipse cx="21" cy="54" rx="6" ry="4.4"/><ellipse cx="73" cy="54" rx="6" ry="4.4"/>
        </g>
        <g className="sq-eyes" fill="#592813" stroke="none">
          {[32,62].map(x => <g key={x}><ellipse cx={x} cy="48" rx="4.8" ry="5.4"/><circle cx={x+1.3} cy="46.5" r="1.5" fill="white"/></g>)}
        </g>
        <path fill="#58240e" stroke="none" d="M43 48Q47 46 51 48Q47 55 43 48"/>
        <path fill="none" strokeWidth="1.9" d="M41 54Q47 60 53 54"/>
        {pose === "work" && <g fill="#6695c5" stroke="#28577f"><path d="M16 25C19 -2 73 -2 76 25Z"/><path d="M43 18V5H51V18M13 24H79V30H13Z"/></g>}
      </g>
      <g className="sq-nut">
        <path fill="#f7ab30" d="M26 76Q26 99 47 105Q68 99 68 76Z"/>
        <path fill="#af5721" d="M24 76C24 63 70 63 70 76Q47 73 24 76ZM47 66Q45 61 50 60"/>
        <path fill="#fff8e2" stroke="none" d="M47 97C24 81 42 76 47 84C52 76 70 81 47 97"/>
      </g>
      <path d="M19 68C31 62 39 83 26 85Q13 83 19 68Z"/>
      <path className="sq-paw" d="M75 68C63 62 55 83 68 85Q81 83 75 68Z"/>
      {pose === "search" && <g stroke="#345a56" strokeWidth="4"><path d="M77 58L87 72"/><circle cx="65" cy="47" r="16" fill="#a9e6fa" fillOpacity=".28"/></g>}
      {pose === "read" && <path fill="#fcf2d4" d="M17 70L47 77L77 70V95L47 102L17 95ZM47 77V102"/>}
      {pose === "think" && <g fill="currentColor" stroke="none"><circle cx="82" cy="17" r="3"/><circle cx="94" cy="10" r="5"/></g>}
    </svg>
  );
}

export function ForestFriend() {
  const { t } = useI18n();
  const [wave, setWave] = useState(0);
  return (
    <button className="lk-friend" type="button" aria-label={t("和小松鼠打招呼")} title={t("和小松鼠打招呼")}
      onClick={() => setWave(n => n + 1)}>
      <span key={wave} className={wave ? wave % 2 ? "sq-wave" : "sq-hop" : ""}><Squirrel /></span>
    </button>
  );
}
