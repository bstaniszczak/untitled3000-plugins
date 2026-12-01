// The only module that talks to three-cad-viewer (vendor/three-cad-viewer, exact version in
// VERSION.json). Everything the page needs from the viewer goes through `createViewer`, so an
// upgrade of the vendored viewer touches this file only.
//
// Picking stays three-cad-viewer's own: a click in its tree or a double click in 3D comes
// back as `onPick` (its `lastPick` notification), the Select tool as `onSelection` (its
// `selected` notification), the measure tools as `onMeasure` (`selectedShapeIDs`; the
// viewer answers from the mesh at once, `applyExactMeasurement` replaces the numbers).

import {
  Display,
  Viewer,
  decodeInstancedFormat,
  isInstancedFormat,
  logger,
  version,
} from "./vendor/three-cad-viewer/three-cad-viewer.esm.min.js";

export const VIEWER_VERSION = version;

const VIEWS = ["iso", "top", "bottom", "front", "rear", "left", "right"];
const TOOLS = { tool_distance: "distance", tool_properties: "properties", tool_select: "select" };
const TOOL_TYPES = { distance: "distanceMeasurement", properties: "propertiesMeasurement" };

/** Whether this web view can render: a WebGL 2 context. */
export function webgl2Available() {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2");
    const ok = !!gl;
    gl?.getExtension("WEBGL_lose_context")?.loseContext();
    return ok;
  } catch {
    return false;
  }
}

/**
 * Create the viewer inside `container`.
 * options: {width, height, theme ("light" | "dark"), ortho, control, grid, axes,
 *   edgeColor ("#rrggbb"), transparency}
 * callbacks: {onPick(lastPick), onSelection(selected), onMeasure(ids), onCamera(camera),
 *   onError(message)}
 */
export function createViewer(container, options, callbacks) {
  logger.setLevel("error");
  const displayOptions = {
    cadWidth: options.width,
    height: options.height,
    treeWidth: 240,
    theme: options.theme === "dark" ? "dark" : "light",
    pinning: false,
    glass: true,
    tools: true,
    measureTools: true,
    selectTool: true,
    explodeTool: true,
    zscaleTool: false,
    zebraTool: true,
    // Studio mode loads its HDR presets from the network, which plugin pages never reach
    studioTool: false,
    externalMeasurementBackend: false,
    keymap: { shift: "shiftKey", ctrl: "ctrlKey", meta: "metaKey", alt: "altKey" },
  };
  const notify = (change) => {
    try {
      if (change.lastPick && change.lastPick.new) callbacks.onPick?.(change.lastPick.new);
      if (change.selected) callbacks.onSelection?.(change.selected.new);
      if (change.selectedShapeIDs) callbacks.onMeasure?.(change.selectedShapeIDs.new);
      if (change.position || change.quaternion || change.target || change.zoom) {
        callbacks.onCamera?.();
      }
    } catch (e) {
      callbacks.onError?.(String(e));
    }
  };
  const display = new Display(container, displayOptions);
  const viewer = new Viewer(display, displayOptions, notify);
  let rendered = false;
  let size = { width: options.width, height: options.height };
  let settings = { ...options };
  let overlay = null; // viewer path of the inspector's extra shapes

  const button = (name) =>
    container.querySelector(`input.tcv_button_${name}`) ?? null;
  const clickButton = (name) => {
    const b = button(name);
    if (b) b.click();
    return !!b;
  };
  const buttonOn = (name) => !!button(name)?.parentElement?.classList.contains("tcv_btn_click2");

  function camera() {
    if (!rendered) return null;
    try {
      return {
        position: viewer.getCameraPosition(),
        quaternion: viewer.getCameraQuaternion(),
        target: viewer.getCameraTarget(),
        zoom: viewer.getCameraZoom(),
      };
    } catch {
      return null;
    }
  }

  function viewerOptions(cam) {
    const opts = {
      ortho: settings.ortho !== false,
      control: settings.control === "trackball" ? "trackball" : "orbit",
      axes: !!settings.axes,
      axes0: !!settings.axes0,
      grid: [!!settings.grid, false, false],
      transparent: !!settings.transparent,
      up: "Z",
      tab: "tree",
    };
    if (cam) Object.assign(opts, cam);
    return opts;
  }

  function renderOptions() {
    const edge = /^#[0-9a-f]{6}$/i.test(settings.edgeColor || "")
      ? parseInt(settings.edgeColor.slice(1), 16)
      : 0x707070;
    return {
      edgeColor: edge,
      ambientIntensity: 1.0,
      directIntensity: 1.1,
      metalness: 0.3,
      roughness: 0.65,
      defaultOpacity: settings.transparency ?? 0.5,
      normalLen: 0,
    };
  }

  return {
    get rendered() {
      return rendered;
    },
    version: VIEWER_VERSION,
    camera,

    /** Show `model` (tcv shapes). `cam`: keep this camera (null: fit the model). */
    render(model, cam) {
      // keep what the user switched in the viewer's own toolbar across re-renders
      if (rendered) {
        settings.ortho = viewer.getOrtho();
        settings.axes = viewer.getAxes();
        settings.grid = viewer.getGrids()[0];
      }
      if (rendered) viewer.clear();
      overlay = null;
      viewer.render(model, renderOptions(), viewerOptions(cam));
      rendered = true;
      this.resize(size.width, size.height);
    },

    clear() {
      if (rendered) viewer.clear();
      rendered = false;
      overlay = null;
    },

    /** Visibility per leaf: {viewerPath: [faces, edges]}. */
    setStates(states) {
      if (!rendered) return;
      const current = viewer.getStates();
      const changes = {};
      for (const [path, state] of Object.entries(states)) {
        const now = current[path];
        if (!now || now[0] !== state[0] || now[1] !== state[1]) changes[path] = state;
      }
      if (Object.keys(changes).length) viewer.setStates(changes);
    },

    /** Edge colours per object ({viewerPath: "#rrggbb"}): three-cad-viewer's shapes carry
     * none, so they are set on the rendered groups where the viewer has one. */
    setEdgeColors(colors) {
      if (!rendered) return 0;
      let done = 0;
      for (const [path, color] of Object.entries(colors || {})) {
        if (!/^#[0-9a-f]{6}$/i.test(color)) continue;
        try {
          const group = viewer.nestedGroup?.groups?.[path];
          if (group && typeof group.setEdgeColor === "function") {
            group.setEdgeColor(parseInt(color.slice(1), 16));
            done += 1;
          }
        } catch {
          // no edges of its own in this model
        }
      }
      if (done) viewer.update(true, false);
      return done;
    },

    setTransparent(flag) {
      if (rendered && viewer.getTransparent() !== flag) viewer.setTransparent(flag);
    },

    configure(next) {
      settings = { ...settings, ...next };
      if (!rendered) return;
      if (typeof next.edgeColor === "string" && /^#[0-9a-f]{6}$/i.test(next.edgeColor)) {
        viewer.setEdgeColor(parseInt(next.edgeColor.slice(1), 16));
      }
      if (typeof next.transparency === "number") viewer.setOpacity(next.transparency);
    },

    setTheme(theme) {
      viewer.setTheme(theme === "dark" ? "dark" : "light");
    },

    resize(width, height) {
      size = { width, height };
      if (!rendered) return;
      try {
        viewer.resizeCadView(width, 240, height, true);
      } catch (e) {
        callbacks.onError?.(`resize: ${e}`);
      }
    },

    /** A toolbar action of the editor's commands. */
    action(name) {
      if (!rendered) return false;
      if (VIEWS.includes(name)) {
        viewer.presetCamera(name);
        return true;
      }
      switch (name) {
        case "fit":
          viewer.centerVisibleObjects();
          return clickButton("resize");
        case "reset":
          return clickButton("reset");
        case "toggle_ortho":
          return clickButton("perspective");
        case "toggle_grid":
          return clickButton("grid");
        case "toggle_axes":
          return clickButton("axes");
        case "toggle_axes0":
          return clickButton("axes0");
        case "toggle_clipping": {
          const clip = viewer.state.get("activeTab") === "clip";
          viewer.setActiveTab(clip ? "tree" : "clip");
          return true;
        }
        default:
          if (TOOLS[name]) return clickButton(TOOLS[name]);
          return false;
      }
    },

    /** Which measure / select tool is on ("distance", "properties", "select" or null). */
    activeTool() {
      for (const t of Object.values(TOOLS)) if (buttonOn(t)) return t;
      return null;
    },

    /** Mark components / objects (viewer paths) in the highlight colour; [] clears. */
    highlight(paths) {
      if (!rendered) return [];
      try {
        return viewer.setAgentHighlight(paths);
      } catch (e) {
        callbacks.onError?.(`highlight: ${e}`);
        return paths;
      }
    },

    /** Extra shapes of the inspector under the model's root (null removes them). */
    setOverlay(root, shapes) {
      if (!rendered) return;
      try {
        if (overlay) viewer.removePart(overlay);
        overlay = null;
        if (shapes && typeof shapes === "object") {
          const tree = isInstancedFormat(shapes) ? decodeInstancedFormat(shapes) : shapes;
          const part = { ...tree, name: tree.name || "__inspect__" };
          viewer.addPart(root || "/", part);
          overlay = `${root}/${part.name}`;
        }
      } catch (e) {
        overlay = null;
        callbacks.onError?.(`inspector shapes: ${e}`);
      }
    },

    /**
     * Replace the mesh numbers of the open measurement with exact ones, when it still
     * measures `ids` (viewer component paths). Returns whether it was applied.
     */
    applyExactMeasurement(tool, ids, makeExact) {
      const m = viewer.cadTools?.[TOOL_TYPES[tool]];
      if (!m || !m.responseData) return false;
      const now = (m.selectedShapes || []).map((s) => s.backendId);
      if (now.length !== ids.length || now.some((id, i) => id !== ids[i])) return false;
      const exact = makeExact(m.responseData);
      if (!exact) return false;
      viewer.handleBackendResponse(exact);
      if (typeof m._createPanel === "function" && m.panel) {
        m._createPanel();
        m._makeLines?.();
        m.panel.show(true);
        m._movePanel?.();
        viewer.update(true, false);
      }
      return true;
    },

    /** What the viewer shows, for the editor tests (``probe``). */
    probe() {
      const gl = container.querySelector("canvas");
      return {
        rendered,
        leaves: rendered ? Object.keys(viewer.getStates()).length : 0,
        canvas: gl ? [gl.width, gl.height] : null,
        tool: this.activeTool(),
      };
    },

    /** Pick a node (viewer path) as a click in the viewer's tree does — or one of its
     * faces / edges as a double click does (``component``: its viewer path; editor tests). */
    pickNode(path, component = null, topo = "face") {
      const cut = path.lastIndexOf("/");
      const ref = component ? { path: component, topo, inSolid: true } : null;
      viewer.handlePick(path.slice(0, cut), path.slice(cut + 1), false, false, false, null,
        "leaf", !component, ref);
    },

    /** A PNG data URL of what is shown. */
    async screenshot() {
      const result = await viewer.getImage(`u3k-${Date.now()}`);
      return typeof result?.dataUrl === "string" ? result.dataUrl : null;
    },

    dispose() {
      try {
        viewer.dispose();
      } catch {
        // already gone
      }
    },
  };
}
