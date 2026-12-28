// The 3D "brain" over central memory (owner request 2026-11-02, after the
// Kotlin app's memory graph). Loaded lazily: three.js only when it is opened.
import { useEffect, useRef } from 'react';
import ForceGraph3D from '3d-force-graph';
import type { ForceGraph3DInstance } from '3d-force-graph';
import { useLook } from './look/store';
import { buildGraph } from './memory';
import type { GraphLink, GraphNode, MemItem } from './memory';

export default function MemoryBrain({
  items,
  selected,
  onSelect,
}: {
  items: MemItem[];
  selected: string | null;
  onSelect: (item: MemItem) => void;
}) {
  const {palette, motion} = useLook();
  const host = useRef<HTMLDivElement>(null);
  const graph = useRef<ForceGraph3DInstance | null>(null);
  const byId = useRef(new Map<string, MemItem>());
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;
  const selectedRef = useRef(selected);
  selectedRef.current = selected;

  useEffect(() => {
    const element = host.current as HTMLDivElement;
    const instance = ForceGraph3D({ controlType: 'orbit' })(element)
      .showNavInfo(false)
      .nodeLabel((node: object) => (node as GraphNode).label)
      .nodeVal((node: object) => {
        const row = node as GraphNode;
        return row.hub ? 6 + Math.sqrt(row.size) * 2 : 1.4;
      })
      .nodeOpacity(0.92)
      .linkWidth((link: object) => ((link as GraphLink).kind === 'from' ? 1.2 : 0))
      .linkDirectionalParticleWidth(1.2)
      .onNodeClick((node: object) => {
        const item = byId.current.get((node as GraphNode).id);
        if (item) selectRef.current(item);
      });
    graph.current = instance;
    const fit = () => instance.width(element.clientWidth).height(element.clientHeight);
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(element);
    return () => {
      observer.disconnect();
      instance._destructor();
      graph.current = null;
    };
  }, []);

  useEffect(() => {
    const kinds: Record<string,string> = { family_memory:palette.link, bob_event:palette.muted, bob_fact:palette.warning, hub:palette.action };
    const links = { in:palette.outline, next:palette.link, from:palette.warning, conversation:palette.good };
    graph.current?.backgroundColor(palette.canvas)
      .nodeColor(node => {
        const row = node as GraphNode;
        if (row.id === selectedRef.current) return palette.ink;
        return row.flagged ? palette.attention : kinds[row.hub ? 'hub' : row.kind] ?? palette.muted;
      })
      .linkColor(link => links[(link as GraphLink).kind])
      .linkDirectionalParticles(link => motion === 'full' && ['conversation','from'].includes((link as GraphLink).kind) ? 2 : 0);
  }, [palette,motion]);

  useEffect(() => {
    byId.current = new Map(items.map((item) => [item.source_id, item]));
    const data = buildGraph(items);
    graph.current?.graphData({ nodes: data.nodes.map((node) => ({ ...node })), links: data.links.map((link) => ({ ...link })) });
    const timer = window.setTimeout(() => graph.current?.zoomToFit(motion === 'full' ? 800 : 0, 40), 1600);
    return () => window.clearTimeout(timer);
  }, [items,motion]);

  useEffect(() => {
    // Re-colour so the picked memory lights up.
    graph.current?.nodeColor(graph.current.nodeColor());
  }, [selected]);

  return <div ref={host} className="mem-brain" />;
}
