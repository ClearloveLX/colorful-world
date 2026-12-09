export type ID = string

export type MediaKind = 'image' | 'video' | 'audio' | 'unknown'

export type Model = {
  id: ID
  name: string
  type?: string | null
  preview_image_path?: string | null
  file_count?: number
}

export type Tag = {
  id: ID
  name: string
  category_name?: string | null
  file_count?: number
  /**
   * 标签预览图地址（没有预览图时是 null）。
   * 后端给的是 `/api/tags/<id>/preview?v=…` 独立端点地址而不是 base64：标签数量多，
   * base64 塞进 /api/tags 会让每次首屏多下载几 MB。直接当 <img src> 用即可。
   */
  preview_image_path?: string | null
}

export type MediaItem = {
  id: ID
  title: string
  file_path: string
  file_type: string
  media_kind?: MediaKind | null
  file_size?: number | null
  thumbnail_path?: string | null
  /**
   * 源文件 mtime（秒），仅在没有库内封面、会走 `/api/thumb` 时由后端给出。
   * `/api/thumb` 是 immutable 长缓存，靠这个值当 URL 版本号做失效：
   * 源文件被覆盖 → mtime 变 → URL 变 → 浏览器重新取图。见 `coverUrl()`。
   */
  cover_version?: number | null
  image_width?: number | null
  image_height?: number | null
  video_width?: number | null
  video_height?: number | null
  duration_ms?: number | null
  heat_value?: number | null
  models: Model[]
  tags: Tag[]
  created_at?: string
}
