// #768 Step 9.2: build BPMN XML from a verified process-reality snapshot.
// Labels are escaped, ids are stable (derived from position), and only
// generated elements exist. Edges without exact times are dashed "unknown".

export type RealityVariant = { path: string[]; cases: number; cumulative_share: number };
export type RealityEdge = {
  from: string;
  to: string;
  cases: number;
  occurrences?: number;
  median_hours: number | null;
  p90_hours?: number;
};

export function escapeXml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

/** Activities in first-seen order across the shown variants. */
export function orderedActivities(variants: RealityVariant[]): string[] {
  const seen: string[] = [];
  for (const v of variants) for (const a of v.path) if (!seen.includes(a)) seen.push(a);
  return seen;
}

export function edgeLabel(e: RealityEdge): string {
  const time = e.median_hours == null ? 'time unknown' : `median ${Math.round(e.median_hours)} h`;
  return `${e.cases} cases, ${time}`;
}

export function buildJourneyXml(variants: RealityVariant[], edges: RealityEdge[]): string {
  const acts = orderedActivities(variants);
  const id = (i: number) => `Task_${i}`;
  const index = new Map(acts.map((a, i) => [a, i]));
  const shown = edges.filter((e) => index.has(e.from) && index.has(e.to));
  const W = 150;
  const H = 70;
  const GAP = 80;
  const x = (i: number) => 60 + i * (W + GAP);
  const tasks = acts.map((a, i) => `<bpmn:task id="${id(i)}" name="${escapeXml(a)}"/>`).join('');
  const flows = shown
    .map(
      (e, k) =>
        `<bpmn:sequenceFlow id="Flow_${k}" name="${escapeXml(edgeLabel(e))}" ` +
        `sourceRef="${id(index.get(e.from)!)}" targetRef="${id(index.get(e.to)!)}"/>`,
    )
    .join('');
  const shapes = acts
    .map(
      (_, i) =>
        `<bpmndi:BPMNShape id="${id(i)}_di" bpmnElement="${id(i)}">` +
        `<dc:Bounds x="${x(i)}" y="100" width="${W}" height="${H}"/></bpmndi:BPMNShape>`,
    )
    .join('');
  // Neighbours: straight line. Skips go over the top, back-edges under the
  // bottom, each on its own lane so no line crosses a box or another line.
  let over = 0;
  let under = 0;
  const lines = shown
    .map((e, k) => {
      const a = index.get(e.from)!;
      const b = index.get(e.to)!;
      let points: [number, number][];
      if (b === a + 1) {
        points = [
          [x(a) + W, 135],
          [x(b), 135],
        ];
      } else {
        const top = b > a;
        const lane = top ? 80 - 18 * over++ : 190 + 18 * under++;
        const edgeY = top ? 100 : 170;
        points = [
          [x(a) + W / 2 + (top ? 10 : -10), edgeY],
          [x(a) + W / 2 + (top ? 10 : -10), lane],
          [x(b) + W / 2 + (top ? -10 : 10), lane],
          [x(b) + W / 2 + (top ? -10 : 10), edgeY],
        ];
      }
      const wps = points.map(([px, py]) => `<di:waypoint x="${px}" y="${py}"/>`).join('');
      return `<bpmndi:BPMNEdge id="Flow_${k}_di" bpmnElement="Flow_${k}">${wps}</bpmndi:BPMNEdge>`;
    })
    .join('');
  return (
    '<?xml version="1.0" encoding="UTF-8"?>' +
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" ' +
    'xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI" ' +
    'xmlns:dc="http://www.omg.org/spec/DD/20100524/DC" ' +
    'xmlns:di="http://www.omg.org/spec/DD/20100524/DI" id="Journey" ' +
    'targetNamespace="urn:oracle:journey">' +
    `<bpmn:process id="Observed" isExecutable="false">${tasks}${flows}</bpmn:process>` +
    `<bpmndi:BPMNDiagram id="D"><bpmndi:BPMNPlane id="P" bpmnElement="Observed">` +
    `${shapes}${lines}</bpmndi:BPMNPlane></bpmndi:BPMNDiagram></bpmn:definitions>`
  );
}
