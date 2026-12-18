function Pine({ x, y, size }: { x: number; y: number; size: number }) {
  return <path transform={`translate(${x} ${y}) scale(${size})`} d="M0 -94L-18 -56L-10 -59L-26 -30L-15 -33L-34 -6L-4 -10V0H4V-10L34 -6L15 -33L26 -30L10 -59L18 -56Z"/>;
}

export function Grove() {
  return (
    <svg className="lk-grove" preserveAspectRatio="xMaxYMax slice" viewBox="0 0 480 154" aria-hidden="true" fill="currentColor">
      <circle cx="314" cy="56" r="32" fill="var(--sun)"/>
      <path opacity=".17" d="M0 154Q74 141 165 98T298 85Q353 104 420 70L480 43V154Z"/>
      <g opacity=".36">
        <Pine x={204} y={120} size={.54}/><Pine x={177} y={125} size={.39}/>
        <Pine x={408} y={117} size={.69}/><Pine x={433} y={121} size={.87}/>
        <path d="M30 154Q160 93 264 115T480 85V154Z"/>
      </g>
      <g opacity=".74"><Pine x={463} y={141} size={1.35}/><Pine x={392} y={135} size={.48}/>
        <Pine x={136} y={143} size={.61}/><Pine x={108} y={148} size={.39}/>
        <path d="M42 154Q180 122 265 130T480 105V154Z"/>
      </g>
      <path fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" d="M219 42q6 0 9 5q3 -6 9 -7m9 -12q4 0 6 3q2 -4 6 -4"/>
      <path d="M110 154Q214 113 340 135T480 118V154Z"/>
    </svg>
  );
}

export function Scenery() {
  return (
    <div className="lk-scenery" aria-hidden="true">
      <svg className="lk-woods" viewBox="0 0 1440 310" preserveAspectRatio="none" fill="currentColor">
        <path opacity=".32" d="M0 42Q170 190 379 165T775 241Q998 255 1169 139T1440 74V310H0Z"/>
        <path opacity=".5" d="M0 112Q104 99 328 212T747 280Q1190 101 1440 156V310H0Z"/>
        {[0,1].map(side => <g key={side} transform={side ? "translate(1440 42) scale(-1 1)" : undefined}>
          <Pine x={12} y={224} size={2.2}/><Pine x={87} y={240} size={1.54}/>
          <Pine x={143} y={240} size={.89}/><Pine x={191} y={264} size={1.06}/>
          <Pine x={262} y={267} size={.58}/>
          <path d="M0 175Q227 255 470 291L760 316H0Z"/>
        </g>)}
      </svg>
      <svg className="lk-workshop" viewBox="0 0 360 260" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M36 230H350M85 230V128L172 53L259 128V230M62 135L172 38L282 135M201 63V23H226V85M110 230V154H155V230M186 152H234V198H186ZM210 152V198M186 175H234M30 204H85M259 204H340"/>
        <circle cx="172" cy="108" r="18"/><path d="M154 108H190M172 90V126M210 10Q220 -5 244 4T291 3"/>
        <Pine x={41} y={230} size={1}/><Pine x={312} y={230} size={1.6}/>
      </svg>
      <i/><i/><i/>
    </div>
  );
}
