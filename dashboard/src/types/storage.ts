import type { Region } from '@/types/Region'

export type StorageRegion = Pick<
	Region,
	| 'region'
	| 'display_name'
	| 'provider'
	| 'country_code'
	| 'latitude'
	| 'longitude'
>

export interface StorageBucket {
	name: string
	bucket_name: string
	region: string
	status: 'Active' | 'Suspended'
	endpoint_url: string
	access_key: string
	creation: string
}

export interface BucketCredentials {
	name: string
	bucket_name: string
	region: string
	endpoint_url: string
	access_key: string
	secret_access_key: string
}

export interface BucketUsage {
	used_bytes: number
	object_count: number
	quota_bytes: number | null
	quota_objects: number | null
}

export interface BucketAllowedOrigins {
	name: string
	allowed_origins: string[]
}

export interface ObjectStorage {
	regions: StorageRegion[]
	buckets: StorageBucket[]
}

export interface BucketObject {
	key: string
	size_bytes: number
	last_modified: string
	etag: string
}

export interface BucketObjectPage {
	objects: BucketObject[]
	folders: string[]
	next_offset: string | null
	/** False when a terminated server never had a backup bucket. */
	has_bucket?: boolean
}

/** Which bucket a file browser reads, and the API methods that read it. */
export interface BucketSource {
	/** Sent with every call to name the bucket, such as `{ name }` or `{ resource_id }`. */
	params: Record<string, string>
	list: string
	downloadUrl: string
	remove: string
	/** Absent where files can only be read and deleted. */
	uploadUrl?: string
}
