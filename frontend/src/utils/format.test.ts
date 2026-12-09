import { describe, expect, it } from 'vitest'
import { coverUrl, formatDurationZh, formatFileSize, isVideoFile, mediaKindOf, stripMediaExtension } from './format'

describe('isVideoFile', () => {
  it('recognizes video/audio extensions case-insensitively', () => {
    expect(isVideoFile('mp4')).toBe(true)
    expect(isVideoFile('MP4')).toBe(true)
    expect(isVideoFile('mp3')).toBe(true)
    expect(isVideoFile('m4a')).toBe(true)
  })

  it('rejects images, unknown types and empty values', () => {
    expect(isVideoFile('jpg')).toBe(false)
    expect(isVideoFile('png')).toBe(false)
    expect(isVideoFile('')).toBe(false)
    expect(isVideoFile(null)).toBe(false)
    expect(isVideoFile(undefined)).toBe(false)
  })

  it('returns TRUE for audio — which is why it must not be used to pick an icon', () => {
    // 这是 LightboxFilmstrip 显示错角标（音频显示 ▶）的根因：
    // isVideoFile 语义是"能用播放器播的"，包含音频。要区分图标请用 mediaKindOf。
    expect(isVideoFile('mp3', 'audio')).toBe(true)
    expect(isVideoFile(null, 'audio')).toBe(true)
    expect(mediaKindOf(null, 'audio')).toBe('audio')
    expect(mediaKindOf('mp3', 'audio')).toBe('audio')
    expect(mediaKindOf('mp4', 'video')).toBe('video')
    expect(mediaKindOf('jpg', null)).toBe('image')
    expect(mediaKindOf(null, 'unknown')).toBe('unknown')
  })
})

describe('formatFileSize', () => {
  it('formats bytes, KB, MB and GB', () => {
    expect(formatFileSize(0)).toBeNull()
    expect(formatFileSize(null)).toBeNull()
    expect(formatFileSize(512)).toBe('0.50k')
    expect(formatFileSize(1024 * 1024)).toBe('1.00M')
    expect(formatFileSize(1024 * 1024 * 1024 * 2)).toBe('2.00G')
  })
})

describe('formatDurationZh', () => {
  it('formats seconds/minutes/hours in Chinese', () => {
    expect(formatDurationZh(0)).toBeNull()
    expect(formatDurationZh(null)).toBeNull()
    expect(formatDurationZh(65_000)).toBe('1分05秒')
    expect(formatDurationZh(3_661_000)).toBe('1时01分01秒')
  })
})

describe('stripMediaExtension', () => {
  it('strips a known media extension', () => {
    expect(stripMediaExtension('photo.jpg')).toBe('photo')
    expect(stripMediaExtension('clip.MP4')).toBe('clip')
    expect(stripMediaExtension('no-extension')).toBe('no-extension')
    expect(stripMediaExtension('file.tar.gz')).toBe('file.tar.gz')
  })
})

describe('coverUrl', () => {
  it('prefers the stored thumbnail (video cover) over the original', () => {
    expect(coverUrl({ thumbnail_path: '/api/file?path=Y292ZXI', file_path: '/api/file?path=b3JpZw' }))
      .toBe('/api/file?path=Y292ZXI')
  })

  it('rewrites /api/file to /api/thumb when there is no stored cover', () => {
    expect(coverUrl({ thumbnail_path: null, file_path: '/api/file?path=YWJj' }))
      .toBe('/api/thumb?path=YWJj')
  })

  it('appends cover_version so an overwritten source busts the immutable cache', () => {
    // /api/thumb 是 immutable 长缓存：URL 必须能唯一标识内容，
    // 少了这个版本号，覆盖同名文件后浏览器会一直显示旧图。
    expect(coverUrl({ thumbnail_path: null, file_path: '/api/file?path=YWJj', cover_version: 1730000000 }))
      .toBe('/api/thumb?path=YWJj&v=1730000000')
  })

  it('degrades gracefully when the backend omits cover_version', () => {
    expect(coverUrl({ thumbnail_path: null, file_path: '/api/file?path=YWJj', cover_version: null }))
      .toBe('/api/thumb?path=YWJj')
    expect(coverUrl({ thumbnail_path: null, file_path: '/api/file?path=YWJj' }))
      .toBe('/api/thumb?path=YWJj')
  })

  it('does not touch URLs that are not /api/file', () => {
    expect(coverUrl({ thumbnail_path: null, file_path: 'data:image/svg+xml,%3Csvg%3E' }))
      .toBe('data:image/svg+xml,%3Csvg%3E')
    expect(coverUrl({ thumbnail_path: null, file_path: '' })).toBe('')
  })
})
