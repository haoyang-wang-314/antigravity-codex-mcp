/**
 * 高 DPI 7 状态感知变形粒子球（侧栏 36px / 仪表盘 40px）：
 * - idle:       静谧缓慢呼吸的星环
 * - connecting: 紧凑呼吸核心与向外扩散的雷达波纹
 * - thinking:   3D 旋转斐波那契神经球体与突触连线脉冲
 * - coding:     双倾角原子轨道粒子流（Orbital Helix）
 * - executing:  高能动力学核心与高速旋转火花节点
 * - completed:  弹性脉冲扩散 -> 虚线圆环 + 中心对勾动画（完成后自动停止 rAF）
 * - failed:     阻尼水平颤动 -> 珊瑚红虚线环 + 中心叉号动画（完成后自动停止 rAF）
 *
 * 页面隐藏（document.hidden）时自动暂停动画帧，保持 0% 后台 CPU 占用。
 */

import { t } from "./i18n.js";
import type { CallStep } from "./shared.js";

export type OrbState =
  | "idle"
  | "connecting"
  | "thinking"
  | "coding"
  | "executing"
  | "completed"
  | "failed";

interface Point3D {
  x: number;
  y: number;
  z: number;
  ringAngle: number;
  orbitTrack: number;
  orbitOffset: number;
  radius: number;
  phase: number;
}

interface ProjectedPoint {
  x: number;
  y: number;
  z: number;
  rx: number;
  ry: number;
  rz: number;
  r: number;
  idx: number;
}

// 根据任务运行态及最新步骤类型解析粒子球对应的视觉阶段
export function resolveOrbPhase(
  isRunning: boolean,
  status?: string,
  steps?: CallStep[],
): OrbState {
  if (!isRunning) {
    if (!status) return "idle";
    return status === "completed" ? "completed" : "failed";
  }
  const latest = steps?.length ? steps[steps.length - 1] : null;
  if (!latest) return "connecting";
  switch (latest.kind) {
    case "fileChange":
      return "coding";
    case "commandExecution":
      return "executing";
    case "reasoning":
    case "plan":
    case "webSearch":
    case "mcpToolCall":
    case "dynamicToolCall":
    case "agentMessage":
    default:
      return "thinking";
  }
}

export function phaseColor(phase: OrbState): string {
  switch (phase) {
    case "coding":
      return "var(--fg-info)";
    case "executing":
      return "var(--fg-warn)";
    case "completed":
      return "var(--fg-ok)";
    case "failed":
      return "var(--fg-err)";
    case "connecting":
    case "thinking":
      return "var(--fg-accent)";
    default:
      return "var(--fg-muted)";
  }
}

export function phaseBadgeLabel(phase: OrbState): string {
  switch (phase) {
    case "connecting":
      return t("phaseConnecting");
    case "thinking":
      return t("phaseThinking");
    case "coding":
      return t("phaseCoding");
    case "executing":
      return t("phaseExecuting");
    case "completed":
      return t("phaseCompleted");
    case "failed":
      return t("phaseFailed");
    default:
      return t("phaseIdle");
  }
}

export function phaseTitle(phase: OrbState, elapsed: string): string {
  switch (phase) {
    case "connecting":
      return t("orbWaiting", { time: elapsed });
    case "thinking":
      return t("orbThinking", { time: elapsed });
    case "coding":
      return t("orbCoding", { time: elapsed });
    case "executing":
      return t("orbExecuting", { time: elapsed });
    case "completed":
      return t("orbCompleted");
    case "failed":
      return t("orbFailed");
    default:
      return t("orbIdle");
  }
}

// 使用黄金角在球面生成均匀分布的斐波那契采样点及各阶段轨道参数
function generatePoints(count: number): Point3D[] {
  const points: Point3D[] = [];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < count; i++) {
    const y = 1 - (i / (count - 1)) * 2;
    const ringRadius = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * i;
    points.push({
      x: Math.cos(theta) * ringRadius,
      y,
      z: Math.sin(theta) * ringRadius,
      ringAngle: (i / count) * Math.PI * 2 - Math.PI / 2,
      orbitTrack: i % 2,
      orbitOffset: (i / count) * Math.PI * 2,
      radius: i % 5 === 0 ? 1.55 : i % 3 === 0 ? 1.15 : 0.85,
      phase: (i * 0.83) % (Math.PI * 2),
    });
  }
  return points;
}

function easeOutCubic(x: number): number {
  const t = Math.max(0, Math.min(1, x));
  return 1 - (1 - t) ** 3;
}

export class ParticleOrb {
  private canvas: HTMLCanvasElement;
  private ctx: CanvasRenderingContext2D;
  private points: Point3D[];
  private size: number;
  private state: OrbState = "idle";
  private prevState: OrbState = "idle";
  private hasInitialState = false;
  private trans = 1;
  private iconProgress = 1;
  private burst = 0;
  private shake = 0;
  private angleY = 0.8;
  private angleX = 0.25;
  private rafId = 0;
  private lastTime = 0;
  private reducedMotion: boolean;
  private boundVisHandler: () => void;

  constructor(canvas: HTMLCanvasElement, size = 38, pointCount = 26) {
    this.canvas = canvas;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("2D canvas context unavailable");
    this.ctx = ctx;
    this.size = size;
    this.points = generatePoints(pointCount);
    this.reducedMotion =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    this.setupCanvas();
    this.boundVisHandler = () => {
      if (document.hidden) {
        this.stopLoop();
      } else {
        this.schedule();
      }
    };
    document.addEventListener("visibilitychange", this.boundVisHandler);
    this.schedule();
  }

  // 依据设备像素比（上限 2.5）配置高清画布尺寸
  private setupCanvas(): void {
    const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    this.canvas.width = Math.round(this.size * dpr);
    this.canvas.height = Math.round(this.size * dpr);
    this.canvas.style.width = `${this.size}px`;
    this.canvas.style.height = `${this.size}px`;
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  // 切换粒子球目标状态并触发过渡插值或终态动画
  public setState(next: OrbState): void {
    if (!this.hasInitialState) {
      this.hasInitialState = true;
      this.state = next;
      this.prevState = next;
      this.trans = 1;
      this.iconProgress = next === "completed" || next === "failed" ? 1 : 0;
      this.burst = 0;
      this.shake = 0;
      this.schedule();
      return;
    }
    if (this.state === next) {
      if (!this.rafId) this.drawFrame(performance.now() / 1000, 0.016);
      return;
    }
    this.prevState = this.state;
    this.state = next;
    this.trans = this.reducedMotion ? 1 : 0;
    if (next === "completed") {
      this.iconProgress = this.reducedMotion ? 1 : 0;
      this.burst = this.reducedMotion ? 0 : 1;
    } else if (next === "failed") {
      this.iconProgress = this.reducedMotion ? 1 : 0;
      this.shake = this.reducedMotion ? 0 : 1;
    }
    this.schedule();
  }

  public redraw(): void {
    this.drawFrame(performance.now() / 1000, 0);
  }

  private stopLoop(): void {
    if (this.rafId) {
      window.cancelAnimationFrame(this.rafId);
      this.rafId = 0;
    }
  }

  private schedule(): void {
    if (this.rafId || document.hidden) return;
    this.lastTime = performance.now();
    const tick = (now: number) => {
      this.rafId = 0;
      if (document.hidden) return;
      const dt = Math.min(0.05, Math.max(0.001, (now - this.lastTime) / 1000));
      this.lastTime = now;
      const keepGoing = this.drawFrame(now / 1000, dt);
      if (keepGoing && !this.reducedMotion) {
        this.rafId = window.requestAnimationFrame(tick);
      }
    };
    this.rafId = window.requestAnimationFrame(tick);
  }

  public destroy(): void {
    this.stopLoop();
    document.removeEventListener("visibilitychange", this.boundVisHandler);
  }

  private posForState(
    st: OrbState,
    p: Point3D,
    t: number,
    cx: number,
    cy: number,
    R: number,
  ): Omit<ProjectedPoint, "idx"> {
    if (st === "thinking") {
      const cosY = Math.cos(this.angleY);
      const sinY = Math.sin(this.angleY);
      const cosX = Math.cos(this.angleX);
      const sinX = Math.sin(this.angleX);
      const w = 1 + Math.sin(t * 2.8 + p.phase) * 0.04;
      const x1 = p.x * w * cosY - p.z * w * sinY;
      const z1 = p.x * w * sinY + p.z * w * cosY;
      const y2 = p.y * w * cosX - z1 * sinX;
      const z2 = p.y * w * sinX + z1 * cosX;
      const persp = 2.6 / (2.6 - z2);
      return {
        x: cx + x1 * R * persp,
        y: cy + y2 * R * persp,
        z: z2,
        rx: x1,
        ry: y2,
        rz: z2,
        r: p.radius * (0.56 + (z2 + 1) * 0.3),
      };
    }
    if (st === "coding") {
      const dir = p.orbitTrack === 0 ? 1 : -1;
      const a = p.orbitOffset + t * 2.2 * dir;
      const tilt = p.orbitTrack === 0 ? 0.56 : -0.56;
      const ex = Math.cos(a) * R * 1.05;
      const ey = Math.sin(a) * R * 0.44;
      const x = ex * Math.cos(tilt) - ey * Math.sin(tilt);
      const y = ex * Math.sin(tilt) + ey * Math.cos(tilt);
      const z = Math.sin(a);
      return { x: cx + x, y: cy + y, z, rx: x / R, ry: y / R, rz: z, r: 0.95 + (z + 1) * 0.32 };
    }
    if (st === "executing") {
      const ay = this.angleY * 1.75;
      const cosY = Math.cos(ay);
      const sinY = Math.sin(ay);
      const pulse = 0.92 + Math.sin(t * 6.5 + p.phase) * 0.12;
      const x1 = p.x * pulse * cosY - p.z * pulse * sinY;
      const z1 = p.x * pulse * sinY + p.z * pulse * cosY;
      const y2 = p.y * pulse;
      const persp = 2.5 / (2.5 - z1);
      return {
        x: cx + x1 * R * persp,
        y: cy + y2 * R * persp,
        z: z1,
        rx: x1,
        ry: y2,
        rz: z1,
        r: p.radius * (0.62 + (z1 + 1) * 0.32),
      };
    }
    if (st === "connecting") {
      const a = p.ringAngle + t * 0.7;
      const kR = R * (0.48 + Math.sin(t * 3.2 + p.phase) * 0.08);
      return { x: cx + Math.cos(a) * kR, y: cy + Math.sin(a) * kR, z: 0.2, rx: 0, ry: 0, rz: 0, r: 0.95 };
    }
    if (st === "idle") {
      const a = p.ringAngle + t * 0.12;
      const breath = R * (0.94 + Math.sin(t * 1.4 + p.ringAngle * 2) * 0.03);
      return { x: cx + Math.cos(a) * breath, y: cy + Math.sin(a) * breath, z: 0, rx: 0, ry: 0, rz: 0, r: 0.85 };
    }
    const burstScale = st === "completed" ? 1 + Math.sin(this.burst * Math.PI) * 0.14 : 1;
    const shakeX = st === "failed" ? Math.sin(this.shake * Math.PI * 4) * this.shake * 2.4 : 0;
    const ringR = R * 0.98 * burstScale;
    return {
      x: cx + shakeX + Math.cos(p.ringAngle) * ringR,
      y: cy + Math.sin(p.ringAngle) * ringR,
      z: 0,
      rx: 0,
      ry: 0,
      rz: 0,
      r: 0.92,
    };
  }

  // 结合当前深浅色主题与阶段语义生成粒子/连线 RGB 调色板
  private resolvePalette(): { main: string; acc: string; line: string } {
    const isDark = document.documentElement.dataset.theme === "dark";
    if (this.state === "failed") {
      return isDark
        ? { main: "248,113,113", acc: "252,165,165", line: "248,113,113" }
        : { main: "220,38,38", acc: "239,68,68", line: "220,38,38" };
    }
    if (this.state === "completed") {
      return isDark
        ? { main: "148,163,184", acc: "52,211,153", line: "148,163,184" }
        : { main: "100,116,139", acc: "5,150,105", line: "148,163,184" };
    }
    if (this.state === "executing") {
      return isDark
        ? { main: "226,232,240", acc: "251,191,36", line: "148,163,184" }
        : { main: "30,41,59", acc: "217,119,6", line: "100,116,139" };
    }
    if (this.state === "coding") {
      return isDark
        ? { main: "226,232,240", acc: "56,189,248", line: "56,189,248" }
        : { main: "30,41,59", acc: "2,132,199", line: "2,132,199" };
    }
    if (this.state === "thinking") {
      return isDark
        ? { main: "226,232,240", acc: "96,165,250", line: "148,163,184" }
        : { main: "30,41,59", acc: "37,99,235", line: "100,116,139" };
    }
    if (this.state === "connecting") {
      return isDark
        ? { main: "148,163,184", acc: "96,165,250", line: "96,165,250" }
        : { main: "71,85,105", acc: "37,99,235", line: "37,99,235" };
    }
    return isDark
      ? { main: "148,163,184", acc: "148,163,184", line: "148,163,184" }
      : { main: "148,163,184", acc: "100,116,139", line: "148,163,184" };
  }

  private drawFrame(t: number, dt: number): boolean {
    const isDark = document.documentElement.dataset.theme === "dark";
    if (!this.reducedMotion) {
      this.angleY += dt * 1.1;
      this.angleX = 0.26 + Math.sin(t * 0.85) * 0.22;
      this.trans = Math.min(1, this.trans + dt * 2.5);
      this.burst = Math.max(0, this.burst - dt * 2.2);
      this.shake = Math.max(0, this.shake - dt * 2.4);
      if (this.state === "completed" || this.state === "failed") {
        this.iconProgress = Math.min(1, this.iconProgress + dt * 2.6);
      }
    } else {
      this.trans = 1;
      this.iconProgress = 1;
      this.burst = 0;
      this.shake = 0;
    }

    const ease = easeOutCubic(this.trans);
    const ctx = this.ctx;
    const s = this.size;
    const cx = s / 2;
    const cy = s / 2;
    const R = s * 0.37;
    const pal = this.resolvePalette();

    ctx.clearRect(0, 0, s, s);

    if (this.state === "connecting") {
      for (let k = 0; k < 2; k++) {
        const p = (t * 0.72 + k * 0.5) % 1;
        const rr = R * (0.45 + p * 0.72);
        ctx.strokeStyle = `rgba(${pal.acc}, ${((1 - p) * 0.45).toFixed(3)})`;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.arc(cx, cy, rr, 0, Math.PI * 2);
        ctx.stroke();
      }
    }

    if (this.state === "completed" && this.burst > 0.01) {
      ctx.strokeStyle = `rgba(${pal.acc}, ${(this.burst * 0.42).toFixed(3)})`;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(cx, cy, R * (1 + (1 - this.burst) * 0.25), 0, Math.PI * 2);
      ctx.stroke();
    }

    const rendered: ProjectedPoint[] = this.points.map((p, idx) => {
      const cur = this.posForState(this.state, p, t, cx, cy, R);
      if (ease >= 0.999) return { ...cur, idx };
      const prev = this.posForState(this.prevState, p, t, cx, cy, R);
      return {
        x: prev.x + (cur.x - prev.x) * ease,
        y: prev.y + (cur.y - prev.y) * ease,
        z: prev.z + (cur.z - prev.z) * ease,
        rx: cur.rx,
        ry: cur.ry,
        rz: cur.rz,
        r: prev.r + (cur.r - prev.r) * ease,
        idx,
      };
    });

    if (this.state === "thinking" || this.state === "executing") {
      const edgeMul = this.state === "thinking" ? 1 : 0.65;
      const activeSynapse = Math.floor(t * 5) % rendered.length;
      ctx.lineWidth = 0.6;
      for (let i = 0; i < rendered.length; i++) {
        const a = rendered[i];
        for (let j = i + 1; j < rendered.length; j++) {
          const b = rendered[j];
          const d2 = (a.rx - b.rx) ** 2 + (a.ry - b.ry) ** 2 + (a.rz - b.rz) ** 2;
          if (d2 > 0.64) continue;
          const prox = 1 - Math.sqrt(d2) / 0.8;
          const isSynapse = this.state === "thinking" && (i === activeSynapse || j === activeSynapse);
          const alpha = prox * (isSynapse ? 0.72 : 0.3) * edgeMul * ease;
          ctx.strokeStyle = `rgba(${isSynapse ? pal.acc : pal.line}, ${alpha.toFixed(3)})`;
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          ctx.lineTo(b.x, b.y);
          ctx.stroke();
        }
      }
    } else if (this.state === "coding") {
      for (const tilt of [0.56, -0.56]) {
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(tilt);
        ctx.strokeStyle = `rgba(${pal.acc}, ${(0.18 * ease).toFixed(3)})`;
        ctx.lineWidth = 0.8;
        ctx.beginPath();
        ctx.ellipse(0, 0, R * 1.05, R * 0.44, 0, 0, Math.PI * 2);
        ctx.stroke();
        ctx.restore();
      }
    }

    rendered.sort((a, b) => a.z - b.z);
    for (const p of rendered) {
      const depth = (p.z + 1) / 2;
      const isAcc =
        (this.state === "thinking" && p.idx % 5 === 0) ||
        (this.state === "coding" && p.idx % 4 === 0) ||
        (this.state === "executing" && p.idx % 4 === 0) ||
        (this.state === "connecting" && p.idx % 3 === 0);
      const alpha =
        this.state === "idle"
          ? 0.25 + 0.25 * (0.5 + 0.5 * Math.sin(t * 1.6 + p.idx * 0.4))
          : this.state === "completed" || this.state === "failed"
            ? 0.76
            : 0.22 + depth * 0.76;
      if (isAcc && depth > 0.45) {
        ctx.fillStyle = `rgba(${pal.acc}, 0.16)`;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r * 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.fillStyle = `rgba(${isAcc ? pal.acc : pal.main}, ${alpha.toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r * (s / 38), 0, Math.PI * 2);
      ctx.fill();
    }

    if (this.state === "completed" && ease > 0.4) {
      const prog = easeOutCubic(this.iconProgress);
      const sz = s * 0.18;
      const p1x = cx - sz * 0.82;
      const p1y = cy + sz * 0.05;
      const p2x = cx - sz * 0.16;
      const p2y = cy + sz * 0.7;
      const p3x = cx + sz * 0.92;
      const p3y = cy - sz * 0.65;
      ctx.strokeStyle = isDark ? "rgba(241,245,249,0.95)" : "rgba(15,23,42,0.92)";
      ctx.lineWidth = Math.max(1.75, s * 0.05);
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.beginPath();
      ctx.moveTo(p1x, p1y);
      if (prog <= 0.42) {
        const k = prog / 0.42;
        ctx.lineTo(p1x + (p2x - p1x) * k, p1y + (p2y - p1y) * k);
      } else {
        ctx.lineTo(p2x, p2y);
        const k = (prog - 0.42) / 0.58;
        ctx.lineTo(p2x + (p3x - p2x) * k, p2y + (p3y - p2y) * k);
      }
      ctx.stroke();
    } else if (this.state === "failed" && ease > 0.4) {
      const sz = s * 0.14 * easeOutCubic(this.iconProgress);
      ctx.strokeStyle = `rgba(${pal.main}, 0.94)`;
      ctx.lineWidth = Math.max(1.75, s * 0.05);
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(cx - sz, cy - sz);
      ctx.lineTo(cx + sz, cy + sz);
      ctx.moveTo(cx + sz, cy - sz);
      ctx.lineTo(cx - sz, cy + sz);
      ctx.stroke();
    } else if (this.state === "idle") {
      ctx.fillStyle = `rgba(${pal.main}, 0.45)`;
      ctx.beginPath();
      ctx.arc(cx, cy, Math.max(1.6, s * 0.048), 0, Math.PI * 2);
      ctx.fill();
    }

    const settling =
      this.trans < 0.995 ||
      this.burst > 0.01 ||
      this.shake > 0.01 ||
      ((this.state === "completed" || this.state === "failed") && this.iconProgress < 0.995);
    const continuous =
      this.state === "connecting" ||
      this.state === "thinking" ||
      this.state === "coding" ||
      this.state === "executing" ||
      this.state === "idle";
    return continuous || settling;
  }
}
