// Country shapes of the offline maps: Natural Earth 1:110m TopoJSON bundled with the app
// (world-atlas), so no map service is contacted. `id` is the country's M49 number.
import type { Feature, FeatureCollection, Geometry } from 'geojson'
import { feature } from 'topojson-client'
import type { GeometryCollection, Topology } from 'topojson-specification'
import worldData from 'world-atlas/countries-110m.json'

export type CountryShape = Feature<Geometry, { name: string }>

const topo = worldData as unknown as Topology<{ countries: GeometryCollection<{ name: string }> }>
const WORLD = feature(topo, topo.objects.countries) as FeatureCollection<Geometry, { name: string }>

/** Rings crossing the antimeridian (Russia's Chukotka, Fiji) jump from +180 to -180 and would be
 * drawn as streaks across the whole map: shift their western points by +360° instead. */
function unwrapRing(ring: number[][]): number[][] {
  const crosses = ring.some((p, i) => i > 0 && Math.abs(p[0] - ring[i - 1][0]) > 180)
  return crosses ? ring.map(([x, y]) => [x < 0 ? x + 360 : x, y]) : ring
}

function unwrap(g: Geometry): Geometry {
  if (g.type === 'Polygon') return { ...g, coordinates: g.coordinates.map(unwrapRing) }
  if (g.type === 'MultiPolygon') return { ...g, coordinates: g.coordinates.map((poly) => poly.map(unwrapRing)) }
  return g
}

/** The atlas draws Kosovo but gives it no number: it is 412 in our list of countries. */
const idOf = (f: CountryShape) => f.id ?? (f.properties.name === 'Kosovo' ? '412' : undefined)

// Antarctica (010) is dropped: no honey trade, and it would take a third of the map.
export const COUNTRY_SHAPES: FeatureCollection<Geometry, { name: string }> = {
  ...WORLD,
  features: WORLD.features.filter((f) => f.id !== '010').map((f) => ({ ...f, id: idOf(f), geometry: unwrap(f.geometry) })),
}
