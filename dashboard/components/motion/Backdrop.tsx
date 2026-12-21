"use client";

/**
 * Ambient backdrop — raw WebGL, one full-screen triangle, one fragment shader:
 * a slow domain-warped fbm "aurora" in near-black blue with faint amber and
 * cyan currents, sparse drifting points, and an ultra-faint perspective grid
 * on the horizon. Everything stays within ~4% of the base so panel/data
 * contrast is untouched. It sits at z-index −1 and reads through the gaps.
 *
 * Budget: render scale ≤ 0.75 of CSS px (DPR capped at 1.5, then halved —
 * the field is soft, nobody can tell), ~30 fps, paused on document.hidden,
 * one static frame under calm/off. No WebGL → CSS gradient fallback.
 */
import { useEffect, useRef } from "react";
import type { Motion } from "./settings";

const VERT = `attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}`;

const FRAG = `#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 uRes;uniform float uTime;uniform float uScale;
uniform vec3 uBase;uniform vec3 uAmber;uniform vec3 uCyan;
float hash(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float noise(vec2 p){vec2 i=floor(p),f=fract(p);vec2 u=f*f*(3.-2.*f);
  return mix(mix(hash(i),hash(i+vec2(1.,0.)),u.x),mix(hash(i+vec2(0.,1.)),hash(i+vec2(1.,1.)),u.x),u.y);}
float fbm(vec2 p){float v=0.,a=.5;mat2 m=mat2(1.6,1.2,-1.2,1.6);
  for(int i=0;i<4;i++){v+=a*noise(p);p=m*p;a*=.5;}return v;}
void main(){
  vec2 uv=gl_FragCoord.xy/uRes;
  float asp=uRes.x/uRes.y;
  vec2 p=vec2(uv.x*asp,uv.y)*1.5;
  float t=uTime*.016;
  vec2 q=vec2(fbm(p+vec2(0.,t)),fbm(p+vec2(5.2,1.3)-t));
  vec2 r=vec2(fbm(p+3.2*q+vec2(1.7,9.2)+t*1.3),fbm(p+3.2*q+vec2(8.3,2.8)-t));
  float f=fbm(p+2.8*r);
  vec3 col=uBase+vec3(.006,.012,.026)*f;
  float amb=smoothstep(.52,.70,f)*(1.-smoothstep(.70,.88,f));
  float cyn=smoothstep(.38,.50,r.x)*(1.-smoothstep(.50,.64,r.x));
  col+=uAmber*amb*.018*(.35+uv.y);
  col+=uCyan*cyn*.012*(1.1-uv.y*.6);
  // sparse drifting points, laid out in CSS px so density is DPR-independent
  vec2 px=gl_FragCoord.xy/uScale;
  vec2 cell=floor(px/96.);
  float h=hash(cell);
  if(h>.80){
    float ph=h*6.2831;
    vec2 c=(cell+.5+.32*vec2(sin(uTime*.05+ph),cos(uTime*.04+ph*1.7)))*96.;
    float d=length(px-c);
    float tw=.55+.45*sin(uTime*.6+ph*3.);
    col+=mix(uCyan,uAmber,step(.9,h))*(1.-smoothstep(0.,2.2,d))*.045*tw;
  }
  // perspective grid below a horizon at 26% height, fading toward it
  float hz=.26;
  if(uv.y<hz){
    float k=(hz-uv.y)/hz;
    float z=1./max(k,.02);
    float wx=(uv.x-.5)*asp*z*5.;
    float wz=z*1.6+uTime*.05;
    // line widths grow with depth so they stay ~1.5px on screen
    float lx=1.-smoothstep(0.,.016*z,.5-abs(fract(wx)-.5));
    float lz=1.-smoothstep(0.,.02*z*z,.5-abs(fract(wz)-.5));
    col+=mix(uCyan,uAmber,.35)*max(lx,lz)*.020*pow(k,1.4);
  }
  col+=uAmber*exp(-abs(uv.y-hz)*90.)*.008;
  col+=(hash(gl_FragCoord.xy+uTime)-.5)/255.;
  gl_FragColor=vec4(col,1.);
}`;

function rgb(name: string, fallback: [number, number, number]): [number, number, number] {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const m = /^#([0-9a-f]{6})$/i.exec(v);
  if (!m) return fallback;
  const n = parseInt(m[1], 16);
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
}

// one clock for the page so a motion-level change doesn't restart the drift
const T0 = typeof performance !== "undefined" ? performance.now() : 0;
const STATIC_T = 420; // the frozen frame for calm / off

export function Backdrop({ motion }: { motion: Motion }) {
  const wrap = useRef<HTMLDivElement>(null);
  const cvs = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = cvs.current;
    const box = wrap.current;
    if (!canvas || !box) return;
    const gl = canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, stencil: false, powerPreference: "low-power" });
    const fail = () => {
      box.dataset.fallback = "1";
    };
    if (!gl) return fail();

    const sh = (type: number, src: string) => {
      const s = gl.createShader(type)!;
      gl.shaderSource(s, src);
      gl.compileShader(s);
      return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
    };
    const vs = sh(gl.VERTEX_SHADER, VERT);
    const fs = sh(gl.FRAGMENT_SHADER, FRAG);
    const prog = gl.createProgram()!;
    if (!vs || !fs) return fail();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return fail();
    gl.useProgram(prog);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "p");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const u = (n: string) => gl.getUniformLocation(prog, n);
    const uRes = u("uRes");
    const uTime = u("uTime");
    const uScale = u("uScale");
    gl.uniform3fv(u("uBase"), rgb("--bd-base", [0.008, 0.016, 0.031]));
    gl.uniform3fv(u("uAmber"), rgb("--amber", [1, 0.635, 0.122]));
    gl.uniform3fv(u("uCyan"), rgb("--cyan", [0.337, 0.831, 1]));
    delete box.dataset.fallback;

    const live = motion === "full";
    let raf = 0;
    let last = 0;
    const draw = (sec: number) => {
      gl.uniform1f(uTime, sec);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    };
    const size = () => {
      // ponytail: render-scale knob — raise toward 1.5 if the points look soft
      const scale = Math.min(window.devicePixelRatio || 1, 1.5) * 0.5;
      const w = Math.max(1, Math.round(innerWidth * scale));
      const h = Math.max(1, Math.round(innerHeight * scale));
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
        gl.viewport(0, 0, w, h);
      }
      gl.uniform2f(uRes, w, h);
      gl.uniform1f(uScale, scale);
      // always paint one frame now: a hidden page or a static level still gets a field
      draw(live ? STATIC_T + (performance.now() - T0) / 1000 : STATIC_T);
    };
    const loop = (ms: number) => {
      raf = requestAnimationFrame(loop);
      if (ms - last < 33) return; // ~30 fps cap
      last = ms;
      draw(STATIC_T + (ms - T0) / 1000);
    };
    const start = () => {
      cancelAnimationFrame(raf);
      if (live && !document.hidden) raf = requestAnimationFrame(loop);
    };
    const onVis = () => (document.hidden ? cancelAnimationFrame(raf) : start());
    const onLost = (e: Event) => {
      e.preventDefault();
      cancelAnimationFrame(raf);
      fail();
    };
    size();
    start();
    addEventListener("resize", size);
    document.addEventListener("visibilitychange", onVis);
    canvas.addEventListener("webglcontextlost", onLost);
    return () => {
      cancelAnimationFrame(raf);
      removeEventListener("resize", size);
      document.removeEventListener("visibilitychange", onVis);
      canvas.removeEventListener("webglcontextlost", onLost);
      gl.deleteBuffer(buf);
      gl.deleteProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
    };
  }, [motion]);

  // ponytail: no loseContext() on unmount — StrictMode's simulated remount
  // would get a dead context; the layer lives as long as the page anyway.

  return (
    <div ref={wrap} className="mx-backdrop" aria-hidden="true">
      <canvas ref={cvs} />
    </div>
  );
}
