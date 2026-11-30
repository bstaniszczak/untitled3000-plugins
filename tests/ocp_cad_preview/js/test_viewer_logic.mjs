// The pure helpers of the 3D page (web/viewer_logic.js) under node; run by
// tests/ocp_cad_preview/test_web_logic.py (skipped without node).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import {
  cameraOptions,
  classifyPick,
  displayPlan,
  exactResponse,
  fromViewer,
  isComponent,
  isInstanced,
  leafPaths,
  measurePicks,
  objectOf,
  pickRows,
  rootOf,
  selectionPicks,
  styledModel,
  toViewer,
  treeOf,
  viewerBox,
} from "../../../ocp_cad_preview/web/viewer_logic.js";

const sample = JSON.parse(
  readFileSync(new URL("../data/sample_model.json", import.meta.url), "utf-8"),
);

test("paths: the backend's are the viewer's, the inspector's go under the root", () => {
  assert.equal(rootOf(sample), "/Group");
  assert.equal(rootOf({ id: "/" }), "");
  assert.equal(rootOf({ instances: [], shapes: { id: "/Group", parts: [] } }), "/Group");
  assert.equal(toViewer("/Group", "/Group/plate"), "/Group/plate");
  assert.equal(toViewer("/Group", "/__inspect__/0_1"), "/Group/__inspect__/0_1");
  assert.equal(toViewer("", "/__inspect__/0_1"), "/__inspect__/0_1");
  assert.equal(fromViewer("/Group", "/Group/plate/faces/faces_3"), "/Group/plate/faces/faces_3");
  assert.equal(fromViewer("/Group", "/Group/__inspect__/0_1/faces/faces_0"), "/__inspect__/0_1/faces/faces_0");
  assert.deepEqual(leafPaths(sample), ["/Group/plate", "/Group/pin"]);
  const instanced = { instances: [{}], shapes: sample };
  assert.ok(isInstanced(instanced) && !isInstanced(sample));
  assert.equal(treeOf(instanced), sample);
  assert.deepEqual(leafPaths(instanced), ["/Group/plate", "/Group/pin"]);
});

test("components and their objects", () => {
  assert.equal(objectOf("/Group/box/faces/faces_3"), "/Group/box");
  assert.equal(objectOf("/Group/asm/lid/edges/edges_12"), "/Group/asm/lid");
  assert.equal(objectOf("/Group/box/solids/solids_0"), "/Group/box");
  assert.equal(objectOf("/Group/box"), "/Group/box");
  assert.ok(isComponent("/Group/box/vertices/vertices_0"));
  assert.ok(!isComponent("/Group/box/solids/solids_0"));
  assert.ok(!isComponent("/Group/box"));
});

test("a pick is an object (tree click) or a face / edge (double click)", () => {
  const tree = { path: "/Group", name: "plate", component: "/Group/plate", point: null };
  assert.deepEqual(classifyPick("/Group", tree), {
    path: "/Group/plate",
    component: "/Group/plate",
    object: true,
    point: null,
  });
  const face = {
    path: "/Group",
    name: "plate",
    component: "/Group/plate/faces/faces_6",
    point: [1, 2, 3],
  };
  assert.deepEqual(classifyPick("/Group", face), {
    path: "/Group/plate",
    component: "/Group/plate/faces/faces_6",
    object: false,
    point: [1, 2, 3],
  });
  const inspected = { path: "/Group/__inspect__", name: "0_1", component: "/Group/__inspect__/0_1" };
  assert.equal(classifyPick("/Group", inspected).path, "/__inspect__/0_1");
  assert.equal(classifyPick("/Group", { path: 3 }), null);
});

test("the select tool's selection and the measure ids become picks", () => {
  assert.deepEqual(
    selectionPicks("/Group", { "/Group/plate/edges": [3, 5], "/Group/pin/solids": [0] }),
    [
      { path: "/Group/plate", component: "/Group/plate/edges/edges_3" },
      { path: "/Group/plate", component: "/Group/plate/edges/edges_5" },
      { path: "/Group/pin", component: "/Group/pin" },
    ],
  );
  assert.deepEqual(measurePicks("/Group", ["/Group/plate/faces/faces_1", "/Group/pin", true]), {
    picks: [
      { path: "/Group/plate", component: "/Group/plate/faces/faces_1" },
      { path: "/Group/pin", component: "/Group/pin" },
    ],
    center: true,
  });
  assert.deepEqual(measurePicks("/Group", null), { picks: [], center: false });
});

test("display plan: modes per object, a global override, cleared objects", () => {
  let plan = displayPlan(sample, {}, null, [], 0.5, "shaded");
  assert.deepEqual(plan.states, { "/Group/plate": [1, 1], "/Group/pin": [1, 1] });
  assert.deepEqual(plan.colors, {});
  plan = displayPlan(
    sample,
    {
      "/Group/plate": { mode: "wireframe" },
      "/Group/pin": { mode: "transparent", color: "#ff0000" },
    },
    null,
    [],
    0.4,
    "shaded",
  );
  assert.deepEqual(plan.states, { "/Group/plate": [0, 1], "/Group/pin": [1, 1] });
  assert.deepEqual(plan.colors, { "/Group/pin": { color: "#ff0000", alpha: 0.4 } });
  plan = displayPlan(
    sample, { "/Group/plate": { mode: "hidden" } }, "wireframe", ["/Group/pin"], 0.5, "shaded",
  );
  assert.deepEqual(plan.states, { "/Group/plate": [0, 0], "/Group/pin": [0, 0] });
  plan = displayPlan(sample, {}, "transparent", [], 0.5, "shaded");
  assert.equal(plan.transparent, true);
  assert.deepEqual(plan.colors, {});
});

test("styled model: a copy with colours and alphas", () => {
  const out = styledModel(sample, { "/Group/pin": { color: "#00ff00", alpha: 0.3 } });
  assert.notEqual(out, sample);
  assert.equal(out.parts[1].color, "#00ff00");
  assert.equal(out.parts[1].alpha, 0.3);
  assert.equal(sample.parts[1].color, "#5b9bd5");
  assert.equal(styledModel(sample, {}), sample);
  const wrapped = styledModel({ instances: [], shapes: sample }, { "/Group/pin": { alpha: 0.5 } });
  assert.equal(wrapped.shapes.parts[1].alpha, 0.5);
  assert.deepEqual(wrapped.instances, []);
});

test("exact measurements replace the mesh numbers", () => {
  const mesh = {
    type: "backend_response",
    subtype: "tool_response",
    tool_type: "DistanceMeasurement",
    meshBased: true,
    refpoint1: [0, 0, 0],
    refpoint2: [1, 0, 0],
    result: [
      { distance: 0.99, "⇒ X | Y | Z": [0.99, 0, 0], info: "min" },
      { "point 1": [0, 0, 0], "point 2": [0.99, 0, 0] },
      { angle: 89.9, "reference 1": "normal", "reference 2": "normal" },
    ],
  };
  const out = exactResponse(mesh, { distance: 1, min_points: [[0, 0, 0], [1, 0, 0]], angle_deg: 90 }, false);
  assert.equal(out.meshBased, false);
  assert.equal(out.result[0].distance, 1);
  assert.deepEqual(out.result[0]["⇒ X | Y | Z"], [1, 0, 0]);
  assert.deepEqual(out.result[1]["point 2"], [1, 0, 0]);
  assert.equal(out.result[2].angle, 90);
  assert.equal(mesh.result[0].distance, 0.99); // the input is not changed
  const props = {
    tool_type: "PropertiesMeasurement",
    meshBased: true,
    result: [{ center: [0, 0, 0] }, { area: 3.1 }, { bb: { min: [0, 0, 0] } }],
  };
  const p = exactResponse(props, { area: Math.PI, bbox: { xmin: 0, ymin: 0, zmin: 0, xmax: 2, ymax: 2, zmax: 0 } }, false);
  assert.equal(p.result[1].area, Math.PI);
  assert.deepEqual(p.result[2].bb.size, [2, 2, 0]);
  assert.equal(exactResponse(null, {}, false), null);
  const c = exactResponse(mesh, { distance: 1, center_distance: 2 }, true);
  assert.equal(c.result[0].distance, 2);
});

test("bounding boxes and the pick info rows", () => {
  assert.equal(viewerBox(null), null);
  assert.deepEqual(viewerBox({ min: [0, 0, 0], max: [2, 4, 6] }).center, [1, 2, 3]);
  const rows = pickRows({
    items: [
      {
        path: "/plate",
        kind: "face",
        index: 6,
        geom_type: "PLANE",
        center: [0, 0, 2],
        normal: [0, 0, 1],
        axis: { origin: [1, 2, 3], direction: [0, 0, 1] },
        radius: 2,
        size: 186.4336,
        bbox: { min: [-10, -5, 2], max: [10, 5, 2] },
      },
    ],
    hints: [{ code: '.faces(">Z")', library: "cadquery", count: 1 }, { code: "" }],
    index_form: ".faces()[6]",
  });
  assert.equal(rows.blocks.length, 1);
  assert.deepEqual(rows.blocks[0].rows[0], ["", "face · PLANE"]);
  assert.deepEqual(rows.blocks[0].rows.find((r) => r[0] === "area"), ["area", "186.434"]);
  assert.deepEqual(rows.blocks[0].rows.find((r) => r[0] === "axis"), ["axis", "(0, 0, 1) at (1, 2, 3)"]);
  assert.deepEqual(rows.blocks[0].rows.find((r) => r[0] === "radius"), ["radius", "2"]);
  assert.deepEqual(rows.hints, [{ code: '.faces(">Z")', library: "cadquery", count: 1 }]);
  assert.equal(rows.indexForm, ".faces()[6]");
  assert.deepEqual(pickRows(null), { blocks: [], hints: [], indexForm: "" });
});

test("a saved camera is used only when complete", () => {
  const cam = { position: [1, 2, 3], quaternion: [0, 0, 0, 1], target: [0, 0, 0], zoom: 1 };
  assert.deepEqual(cameraOptions(cam), cam);
  assert.equal(cameraOptions({ ...cam, zoom: "x" }), null);
  assert.equal(cameraOptions(null), null);
});
