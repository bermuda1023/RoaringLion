/**
 * Windy-style animated wind particles (Mapbox GL WebGL custom layer).
 * Ported from ExposureEclipse (`frontend/src/components/Map/WindParticleLayer.tsx`).
 */

import type { Map as MbMap } from 'mapbox-gl';
import { useEffect } from 'react';
import {
  DRAW_FRAG,
  DRAW_VERT,
  QUAD_VERT,
  SCREEN_FRAG,
  UPDATE_FRAG,
} from './WindParticleShaders';

const LAYER_ID = 'ee-wind-particles';
const PARTICLE_RES = 80;
const FADE_OPACITY = 0.94;
const SPEED_FACTOR = 0.6;
const DROP_RATE = 0.003;
const DROP_RATE_BUMP = 0.01;
const POINT_SIZE = 3.5;
const PARTICLE_ALPHA = 0.7;

const RAMP_COLORS: Record<number, string> = {
  0.0: 'rgb(30,41,59)',
  0.25: 'rgb(29,78,216)',
  0.55: 'rgb(180,83,9)',
  0.8: 'rgb(185,28,28)',
  1.0: 'rgb(88,28,135)',
};

export interface ParticleCell {
  lat: number;
  lon: number;
  windKt: number;
  windDirDeg: number | null;
}

interface Props {
  map: MbMap | null;
  enabled: boolean;
  cells: ParticleCell[];
  bbox: [number, number, number, number] | null;
  stepDeg?: number;
}

function buildWindField(
  cells: ParticleCell[],
  bbox: [number, number, number, number],
  step = 0.25,
) {
  const [west, south, east, north] = bbox;
  const cellStep = Math.max(step, 0.25);
  const width = Math.max(2, Math.round((east - west) / cellStep) + 1);
  const height = Math.max(2, Math.round((north - south) / cellStep) + 1);

  const uArr = new Float32Array(width * height);
  const vArr = new Float32Array(width * height);
  const has = new Uint8Array(width * height);
  let uMin = Infinity;
  let uMax = -Infinity;
  let vMin = Infinity;
  let vMax = -Infinity;

  for (const c of cells) {
    if (c.windDirDeg == null) continue;
    const i = Math.round((c.lon - west) / cellStep);
    const j = Math.round((c.lat - south) / cellStep);
    if (i < 0 || i >= width || j < 0 || j >= height) continue;
    const rad = (c.windDirDeg * Math.PI) / 180;
    const u = -c.windKt * Math.sin(rad);
    const v = -c.windKt * Math.cos(rad);
    const idx = j * width + i;
    uArr[idx] = u;
    vArr[idx] = v;
    has[idx] = 1;
    uMin = Math.min(uMin, u);
    uMax = Math.max(uMax, u);
    vMin = Math.min(vMin, v);
    vMax = Math.max(vMax, v);
  }

  const magU = Math.max(Math.abs(uMin), Math.abs(uMax), 1);
  const magV = Math.max(Math.abs(vMin), Math.abs(vMax), 1);
  const finalUMin = -magU;
  const finalUMax = magU;
  const finalVMin = -magV;
  const finalVMax = magV;

  const data = new Uint8Array(width * height * 4);
  for (let i = 0; i < width * height; i++) {
    const u = has[i] ? uArr[i]! : 0;
    const v = has[i] ? vArr[i]! : 0;
    data[i * 4] = Math.round(((u - finalUMin) / (finalUMax - finalUMin)) * 255);
    data[i * 4 + 1] = Math.round(((v - finalVMin) / (finalVMax - finalVMin)) * 255);
    data[i * 4 + 2] = 0;
    data[i * 4 + 3] = 255;
  }
  return {
    data,
    width,
    height,
    uMin: finalUMin,
    uMax: finalUMax,
    vMin: finalVMin,
    vMax: finalVMax,
  };
}

function buildColorRampTexture(gl: WebGLRenderingContext): WebGLTexture {
  const canvas = document.createElement('canvas');
  canvas.width = 256;
  canvas.height = 1;
  const ctx = canvas.getContext('2d')!;
  const grad = ctx.createLinearGradient(0, 0, 256, 0);
  for (const [stop, color] of Object.entries(RAMP_COLORS)) {
    grad.addColorStop(parseFloat(stop), color);
  }
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 256, 1);

  const scaled = document.createElement('canvas');
  scaled.width = 16;
  scaled.height = 16;
  const sctx = scaled.getContext('2d')!;
  for (let y = 0; y < 16; y++) {
    for (let x = 0; x < 16; x++) {
      const idx = y * 16 + x;
      const px = ctx.getImageData(Math.min(255, idx), 0, 1, 1).data;
      sctx.fillStyle = `rgb(${px[0]},${px[1]},${px[2]})`;
      sctx.fillRect(x, y, 1, 1);
    }
  }
  const tex = gl.createTexture()!;
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, scaled);
  return tex;
}

function compileShader(gl: WebGLRenderingContext, type: number, source: string): WebGLShader {
  const s = gl.createShader(type)!;
  gl.shaderSource(s, source);
  gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
    const err = gl.getShaderInfoLog(s) ?? 'unknown';
    gl.deleteShader(s);
    throw new Error(`shader compile: ${err}`);
  }
  return s;
}

function linkProgram(gl: WebGLRenderingContext, vert: string, frag: string): WebGLProgram {
  const p = gl.createProgram()!;
  gl.attachShader(p, compileShader(gl, gl.VERTEX_SHADER, vert));
  gl.attachShader(p, compileShader(gl, gl.FRAGMENT_SHADER, frag));
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) {
    const err = gl.getProgramInfoLog(p) ?? 'unknown';
    gl.deleteProgram(p);
    throw new Error(`program link: ${err}`);
  }
  return p;
}

function createTexture(
  gl: WebGLRenderingContext,
  width: number,
  height: number,
  data: Uint8Array | null,
  filter: number = gl.NEAREST,
): WebGLTexture {
  const tex = gl.createTexture()!;
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, filter);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, filter);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
  return tex;
}

function makeParticleStateTexture(gl: WebGLRenderingContext, res: number): WebGLTexture {
  const state = new Uint8Array(res * res * 4);
  for (let i = 0; i < state.length; i++) state[i] = Math.floor(Math.random() * 256);
  return createTexture(gl, res, res, state, gl.NEAREST);
}

function clearTexture(gl: WebGLRenderingContext, fb: WebGLFramebuffer, tex: WebGLTexture) {
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT);
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
}

function bindAttribute(
  gl: WebGLRenderingContext,
  buffer: WebGLBuffer,
  program: WebGLProgram,
  name: string,
  size: number,
) {
  gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
  const loc = gl.getAttribLocation(program, name);
  if (loc < 0) return;
  gl.enableVertexAttribArray(loc);
  gl.vertexAttribPointer(loc, size, gl.FLOAT, false, 0, 0);
}

interface LayerState {
  gl: WebGLRenderingContext;
  updateProgram: WebGLProgram;
  drawProgram: WebGLProgram;
  screenProgram: WebGLProgram;
  quadBuffer: WebGLBuffer;
  particleIndexBuffer: WebGLBuffer;
  particleStateA: WebGLTexture;
  particleStateB: WebGLTexture;
  screenTextureA: WebGLTexture;
  screenTextureB: WebGLTexture;
  framebuffer: WebGLFramebuffer;
  colorRampTexture: WebGLTexture;
  windTexture: WebGLTexture | null;
  windRes: [number, number];
  windMin: [number, number];
  windMax: [number, number];
  bbox: [number, number, number, number];
  particleCount: number;
  particleRes: number;
  screenWidth: number;
  screenHeight: number;
}

export function WindParticleLayer({ map, enabled, cells, bbox, stepDeg = 0.25 }: Props) {
  useEffect(() => {
    if (!map) return;
    if (!enabled || !bbox || cells.length === 0) {
      try {
        if (map.getLayer(LAYER_ID)) map.removeLayer(LAYER_ID);
      } catch {
        /* map torn down */
      }
      return;
    }

    let state: LayerState | null = null;
    let cancelled = false;
    let trailsDirty = false;
    const markTrailsDirty = () => {
      trailsDirty = true;
    };

    const layer: mapboxgl.CustomLayerInterface = {
      id: LAYER_ID,
      type: 'custom',
      renderingMode: '2d',
      onAdd(_mapArg, gl) {
        try {
          const updateProgram = linkProgram(gl, QUAD_VERT, UPDATE_FRAG);
          const drawProgram = linkProgram(gl, DRAW_VERT, DRAW_FRAG);
          const screenProgram = linkProgram(gl, QUAD_VERT, SCREEN_FRAG);
          const quadBuffer = gl.createBuffer()!;
          gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
          gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 1]), gl.STATIC_DRAW);

          const particleCount = PARTICLE_RES * PARTICLE_RES;
          const indices = new Float32Array(particleCount);
          for (let i = 0; i < particleCount; i++) indices[i] = i;
          const particleIndexBuffer = gl.createBuffer()!;
          gl.bindBuffer(gl.ARRAY_BUFFER, particleIndexBuffer);
          gl.bufferData(gl.ARRAY_BUFFER, indices, gl.STATIC_DRAW);

          const wf = buildWindField(cells, bbox, stepDeg);
          const windTexture = createTexture(gl, wf.width, wf.height, wf.data, gl.LINEAR);
          const particleStateA = makeParticleStateTexture(gl, PARTICLE_RES);
          const particleStateB = makeParticleStateTexture(gl, PARTICLE_RES);
          const canvas = gl.canvas as HTMLCanvasElement;
          const screenTextureA = createTexture(gl, canvas.width, canvas.height, null, gl.NEAREST);
          const screenTextureB = createTexture(gl, canvas.width, canvas.height, null, gl.NEAREST);
          const framebuffer = gl.createFramebuffer()!;
          const colorRampTexture = buildColorRampTexture(gl);
          clearTexture(gl, framebuffer, screenTextureA);
          clearTexture(gl, framebuffer, screenTextureB);

          state = {
            gl,
            updateProgram,
            drawProgram,
            screenProgram,
            quadBuffer,
            particleIndexBuffer,
            particleStateA,
            particleStateB,
            screenTextureA,
            screenTextureB,
            framebuffer,
            colorRampTexture,
            windTexture,
            windRes: [wf.width, wf.height],
            windMin: [wf.uMin, wf.vMin],
            windMax: [wf.uMax, wf.vMax],
            bbox,
            particleCount,
            particleRes: PARTICLE_RES,
            screenWidth: canvas.width,
            screenHeight: canvas.height,
          };
        } catch {
          state = null;
        }
      },
      render(gl, matrix) {
        if (!state || cancelled) return;
        const s = state;
        const canvas = gl.canvas as HTMLCanvasElement;
        if (canvas.width !== s.screenWidth || canvas.height !== s.screenHeight) {
          gl.deleteTexture(s.screenTextureA);
          gl.deleteTexture(s.screenTextureB);
          s.screenTextureA = createTexture(gl, canvas.width, canvas.height, null, gl.NEAREST);
          s.screenTextureB = createTexture(gl, canvas.width, canvas.height, null, gl.NEAREST);
          clearTexture(gl, s.framebuffer, s.screenTextureA);
          clearTexture(gl, s.framebuffer, s.screenTextureB);
          s.screenWidth = canvas.width;
          s.screenHeight = canvas.height;
        }

        gl.disable(gl.BLEND);
        gl.disable(gl.DEPTH_TEST);
        gl.disable(gl.STENCIL_TEST);
        gl.disable(gl.CULL_FACE);

        if (trailsDirty) {
          clearTexture(gl, s.framebuffer, s.screenTextureA);
          clearTexture(gl, s.framebuffer, s.screenTextureB);
          trailsDirty = false;
        }

        // Pass 1: fade previous trails
        gl.bindFramebuffer(gl.FRAMEBUFFER, s.framebuffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, s.screenTextureA, 0);
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.useProgram(s.screenProgram);
        gl.activeTexture(gl.TEXTURE2);
        gl.bindTexture(gl.TEXTURE_2D, s.screenTextureB);
        gl.uniform1i(gl.getUniformLocation(s.screenProgram, 'u_screen'), 2);
        gl.uniform1f(gl.getUniformLocation(s.screenProgram, 'u_opacity'), FADE_OPACITY);
        bindAttribute(gl, s.quadBuffer, s.screenProgram, 'a_pos', 2);
        gl.drawArrays(gl.TRIANGLES, 0, 6);

        // Pass 2: draw particles
        gl.useProgram(s.drawProgram);
        bindAttribute(gl, s.particleIndexBuffer, s.drawProgram, 'a_index', 1);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, s.colorRampTexture);
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, s.windTexture!);
        gl.activeTexture(gl.TEXTURE2);
        gl.bindTexture(gl.TEXTURE_2D, s.particleStateA);
        gl.uniform1i(gl.getUniformLocation(s.drawProgram, 'u_color_ramp'), 0);
        gl.uniform1i(gl.getUniformLocation(s.drawProgram, 'u_wind'), 1);
        gl.uniform1i(gl.getUniformLocation(s.drawProgram, 'u_particles'), 2);
        gl.uniform1f(gl.getUniformLocation(s.drawProgram, 'u_particles_res'), s.particleRes);
        gl.uniform2f(gl.getUniformLocation(s.drawProgram, 'u_wind_min'), s.windMin[0], s.windMin[1]);
        gl.uniform2f(gl.getUniformLocation(s.drawProgram, 'u_wind_max'), s.windMax[0], s.windMax[1]);
        gl.uniform4f(gl.getUniformLocation(s.drawProgram, 'u_bbox'), s.bbox[0], s.bbox[1], s.bbox[2], s.bbox[3]);
        gl.uniformMatrix4fv(gl.getUniformLocation(s.drawProgram, 'u_matrix'), false, matrix);
        gl.uniform1f(gl.getUniformLocation(s.drawProgram, 'u_point_size'), POINT_SIZE);
        gl.uniform1f(gl.getUniformLocation(s.drawProgram, 'u_particle_alpha'), PARTICLE_ALPHA);
        gl.drawArrays(gl.POINTS, 0, s.particleCount);

        // Pass 3: composite onto map
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
        gl.useProgram(s.screenProgram);
        gl.activeTexture(gl.TEXTURE2);
        gl.bindTexture(gl.TEXTURE_2D, s.screenTextureA);
        gl.uniform1i(gl.getUniformLocation(s.screenProgram, 'u_screen'), 2);
        gl.uniform1f(gl.getUniformLocation(s.screenProgram, 'u_opacity'), 1.0);
        bindAttribute(gl, s.quadBuffer, s.screenProgram, 'a_pos', 2);
        gl.drawArrays(gl.TRIANGLES, 0, 6);
        gl.disable(gl.BLEND);

        // Pass 4: advect particles
        gl.bindFramebuffer(gl.FRAMEBUFFER, s.framebuffer);
        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, s.particleStateB, 0);
        gl.viewport(0, 0, s.particleRes, s.particleRes);
        gl.useProgram(s.updateProgram);
        bindAttribute(gl, s.quadBuffer, s.updateProgram, 'a_pos', 2);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, s.windTexture!);
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_2D, s.particleStateA);
        gl.uniform1i(gl.getUniformLocation(s.updateProgram, 'u_wind'), 0);
        gl.uniform1i(gl.getUniformLocation(s.updateProgram, 'u_particles'), 1);
        gl.uniform1f(gl.getUniformLocation(s.updateProgram, 'u_rand_seed'), Math.random());
        gl.uniform2f(gl.getUniformLocation(s.updateProgram, 'u_wind_res'), s.windRes[0], s.windRes[1]);
        gl.uniform2f(gl.getUniformLocation(s.updateProgram, 'u_wind_min'), s.windMin[0], s.windMin[1]);
        gl.uniform2f(gl.getUniformLocation(s.updateProgram, 'u_wind_max'), s.windMax[0], s.windMax[1]);
        gl.uniform1f(gl.getUniformLocation(s.updateProgram, 'u_speed_factor'), SPEED_FACTOR);
        gl.uniform1f(gl.getUniformLocation(s.updateProgram, 'u_drop_rate'), DROP_RATE);
        gl.uniform1f(gl.getUniformLocation(s.updateProgram, 'u_drop_rate_bump'), DROP_RATE_BUMP);
        gl.drawArrays(gl.TRIANGLES, 0, 6);

        const tmpP = s.particleStateA;
        s.particleStateA = s.particleStateB;
        s.particleStateB = tmpP;
        const tmpS = s.screenTextureA;
        s.screenTextureA = s.screenTextureB;
        s.screenTextureB = tmpS;

        // Restore Mapbox GL state
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.bindBuffer(gl.ARRAY_BUFFER, null);
        gl.useProgram(null);
        for (let i = 0; i < 4; i++) gl.disableVertexAttribArray(i);
        gl.enable(gl.BLEND);
        gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
        gl.clearColor(0, 0, 0, 0);
        for (let u = 0; u < 3; u++) {
          gl.activeTexture(gl.TEXTURE0 + u);
          gl.bindTexture(gl.TEXTURE_2D, null);
        }
        gl.activeTexture(gl.TEXTURE0);
        map.triggerRepaint();
      },
      onRemove(_mapArg, gl) {
        if (!state) return;
        gl.deleteProgram(state.updateProgram);
        gl.deleteProgram(state.drawProgram);
        gl.deleteProgram(state.screenProgram);
        gl.deleteBuffer(state.quadBuffer);
        gl.deleteBuffer(state.particleIndexBuffer);
        gl.deleteTexture(state.particleStateA);
        gl.deleteTexture(state.particleStateB);
        gl.deleteTexture(state.screenTextureA);
        gl.deleteTexture(state.screenTextureB);
        if (state.windTexture) gl.deleteTexture(state.windTexture);
        gl.deleteTexture(state.colorRampTexture);
        gl.deleteFramebuffer(state.framebuffer);
        state = null;
      },
    };

    const attach = () => {
      if (cancelled) return;
      try {
        if (map.getLayer(LAYER_ID)) map.removeLayer(LAYER_ID);
        map.addLayer(layer);
      } catch {
        /* ignore */
      }
    };
    if (map.isStyleLoaded()) attach();
    else map.once('idle', attach);
    map.on('move', markTrailsDirty);

    return () => {
      cancelled = true;
      try {
        map.off('move', markTrailsDirty);
        if (map.getLayer(LAYER_ID)) map.removeLayer(LAYER_ID);
      } catch {
        /* torn down */
      }
    };
  }, [map, enabled, cells, bbox, stepDeg]);

  return null;
}
