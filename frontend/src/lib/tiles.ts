export const TILE_CACHE = 'muzdyq-tiles-v2'

/**
 * OpenFreeMap vector styles. The public instance needs no API key, has no
 * request quota, and its terms allow small user-triggered offline downloads
 * (up to 3,000 tiles / 50 MB per download, at most 4 parallel requests).
 *
 * Do not switch this back to tile.openstreetmap.org: OSM's tile usage policy
 * forbids prefetch/offline features and may block the whole app with 403s.
 */
export const BASEMAP_STYLES = {
  green: 'https://tiles.openfreemap.org/styles/positron',
  detailed: 'https://tiles.openfreemap.org/styles/liberty',
} as const

export type TileSource = keyof typeof BASEMAP_STYLES

/** TileJSON used by the default OpenFreeMap styles. */
const FALLBACK_TILEJSON_URL = 'https://tiles.openfreemap.org/backup_planet'

/** Used only if neither the style nor its TileJSON can be read. */
const DEFAULT_TILE_TEMPLATE =
  'https://tiles.openfreemap.org/planet/{z}/{x}/{y}.pbf'

export interface GeoBounds {
  west: number
  south: number
  east: number
  north: number
}

export interface TileCoord {
  x: number
  y: number
  z: number
}

export function lonToTileX(lon: number, zoom: number): number {
  const n = 2 ** zoom
  return ((lon + 180) / 360) * n
}

export function latToTileY(lat: number, zoom: number): number {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat))
  const radians = (clamped * Math.PI) / 180
  const n = 2 ** zoom
  return ((1 - Math.log(Math.tan(radians) + 1 / Math.cos(radians)) / Math.PI) / 2) * n
}

export function tileUrl(template: string, tile: TileCoord): string {
  return template
    .replace('{z}', String(tile.z))
    .replace('{x}', String(tile.x))
    .replace('{y}', String(tile.y))
}

interface TileJsonDocument {
  tiles?: unknown
}

interface StyleDocument {
  sprite?: unknown
  sources?: unknown
}

function firstTileTemplate(data: TileJsonDocument): string | null {
  if (!Array.isArray(data.tiles)) return null
  return data.tiles.find((value): value is string => typeof value === 'string') ?? null
}

function vectorTileJsonUrl(style: StyleDocument): string | null {
  if (!style.sources || typeof style.sources !== 'object') return null
  for (const source of Object.values(style.sources)) {
    if (!source || typeof source !== 'object') continue
    const candidate = source as { type?: unknown; url?: unknown }
    if (candidate.type === 'vector' && typeof candidate.url === 'string') {
      return candidate.url
    }
  }
  return null
}

/** Inclusive tile range covering a geographic bounding box at one zoom. */
export function tilesForBoundsAtZoom(bounds: GeoBounds, zoom: number): TileCoord[] {
  const n = 2 ** zoom
  const minX = Math.max(0, Math.floor(lonToTileX(bounds.west, zoom)))
  const maxX = Math.min(n - 1, Math.floor(lonToTileX(bounds.east, zoom)))
  const northY = Math.max(0, Math.floor(latToTileY(bounds.north, zoom)))
  const southY = Math.min(n - 1, Math.floor(latToTileY(bounds.south, zoom)))

  const tiles: TileCoord[] = []
  for (let x = minX; x <= maxX; x += 1) {
    for (let y = northY; y <= southY; y += 1) {
      tiles.push({ x, y, z: zoom })
    }
  }
  return tiles
}

export function tilesForBounds(
  bounds: GeoBounds,
  zooms: readonly number[],
  limit = 800,
): TileCoord[] {
  const unique = new Map<string, TileCoord>()
  for (const zoom of zooms) {
    for (const tile of tilesForBoundsAtZoom(bounds, zoom)) {
      unique.set(`${tile.z}/${tile.x}/${tile.y}`, tile)
      if (unique.size >= limit) return [...unique.values()]
    }
  }
  return [...unique.values()]
}

export function boundsFromPoints(
  points: Array<{ lat: number; lon: number }>,
  paddingDegrees = 0.05,
): GeoBounds {
  if (!points.length) {
    return { west: 76.85, south: 42.95, east: 77.35, north: 43.18 }
  }
  let west = 180
  let east = -180
  let south = 90
  let north = -90
  for (const point of points) {
    west = Math.min(west, point.lon)
    east = Math.max(east, point.lon)
    south = Math.min(south, point.lat)
    north = Math.max(north, point.lat)
  }
  return {
    west: west - paddingDegrees,
    south: south - paddingDegrees,
    east: east + paddingDegrees,
    north: north + paddingDegrees,
  }
}

export function estimateDownloadBytes(tileCount: number): number {
  // OpenFreeMap vector tiles are typically 30–100 KB depending on density.
  // Keep the estimate high so contributors on mobile data are not surprised.
  return tileCount * 40 * 1024
}

export interface DownloadTilesOptions {
  source?: TileSource
  onProgress?: (done: number, total: number) => void
  signal?: AbortSignal
  concurrency?: number
}

export interface DownloadTilesResult {
  saved: number
  failed: number
  total: number
}

async function cacheRequest(cache: Cache, url: string): Promise<void> {
  if (await cache.match(url)) return
  const response = await fetch(url, { mode: 'cors', credentials: 'omit' })
  if (!response.ok) throw new Error(`Resource ${response.status}`)
  await cache.put(url, response.clone())
}

async function readTileJson(
  cache: Cache,
  url: string,
): Promise<string | null> {
  try {
    const response = await fetch(url, { mode: 'cors', credentials: 'omit' })
    if (!response.ok) return null
    const data = (await response.clone().json()) as TileJsonDocument
    await cache.put(url, response)
    return firstTileTemplate(data)
  } catch {
    return null
  }
}

/**
 * Cache the style, sprite and TileJSON so a reload works offline, and return the
 * exact versioned tile template the style will request. Glyphs are left to the
 * service worker, which caches them as labels are first rendered.
 */
async function prefetchStyle(cache: Cache, styleUrl: string): Promise<string> {
  let tileJsonUrl = FALLBACK_TILEJSON_URL
  try {
    const response = await fetch(styleUrl, { mode: 'cors', credentials: 'omit' })
    if (response.ok) {
      const style = (await response.clone().json()) as StyleDocument
      await cache.put(styleUrl, response)
      tileJsonUrl = vectorTileJsonUrl(style) ?? tileJsonUrl
      if (typeof style.sprite === 'string') {
        const sprite = style.sprite
        await Promise.allSettled(
          ['', '@2x'].flatMap((density) => [
            cacheRequest(cache, `${sprite}${density}.json`),
            cacheRequest(cache, `${sprite}${density}.png`),
          ]),
        )
      }
    }
  } catch {
    // Fall through to the default TileJSON.
  }
  return (await readTileJson(cache, tileJsonUrl)) ?? DEFAULT_TILE_TEMPLATE
}

/**
 * Fetch a region into the Cache API so MapLibre can use it offline. Safe to
 * run repeatedly: already cached tiles are reused.
 */
export async function downloadTiles(
  bounds: GeoBounds,
  zooms: readonly number[],
  options: DownloadTilesOptions = {},
): Promise<DownloadTilesResult> {
  if (typeof caches === 'undefined') {
    throw new Error('Offline tile storage is not supported by this browser')
  }
  const tiles = tilesForBounds(bounds, zooms)
  const source = options.source ?? 'green'
  const cache = await caches.open(TILE_CACHE)
  // OpenFreeMap asks for at most four parallel requests per download.
  const concurrency = Math.min(options.concurrency ?? 4, 4)
  const template = await prefetchStyle(cache, BASEMAP_STYLES[source])

  let done = 0
  let saved = 0
  let failed = 0
  let cursor = 0

  options.onProgress?.(0, tiles.length)

  async function worker(): Promise<void> {
    while (cursor < tiles.length) {
      const tile = tiles[cursor]
      cursor += 1
      if (!tile) break
      if (options.signal?.aborted) return
      const url = tileUrl(template, tile)
      try {
        const cached = await cache.match(url)
        if (!cached) {
          const response = await fetch(url, { mode: 'cors', credentials: 'omit' })
          if (!response.ok) throw new Error(`Tile ${response.status}`)
          await cache.put(url, response.clone())
          saved += 1
        }
      } catch {
        failed += 1
      } finally {
        done += 1
        options.onProgress?.(done, tiles.length)
      }
    }
  }

  await Promise.all(Array.from({ length: concurrency }, () => worker()))
  return { saved, failed, total: tiles.length }
}

export async function countCachedTiles(): Promise<number> {
  if (typeof caches === 'undefined') return 0
  try {
    const cache = await caches.open(TILE_CACHE)
    return (await cache.keys()).length
  } catch {
    return 0
  }
}
