from datetime import datetime

from central.api.models.base import ResponseModel


class PreferenceEvent(ResponseModel):
	event_type: str
	email_enabled: int


class NotificationPreference(ResponseModel):
	category: str
	email_enabled: int
	in_app_enabled: int
	frequency: str | None
	events: list[PreferenceEvent]


class SavedNotificationPreference(NotificationPreference):
	name: str


class SavePreferencesResponse(ResponseModel):
	saved: bool
	digest_hour: int
	preferences: list[SavedNotificationPreference]


class CatalogEvent(ResponseModel):
	event_type: str
	title: str
	severity: str | None
	is_critical: int


class CatalogCategory(ResponseModel):
	category: str
	label: str
	events: list[CatalogEvent]


class UserPreferences(ResponseModel):
	time_zone: str
	digest_hour: int
	preferences: list[NotificationPreference]
	catalog: list[CatalogCategory]
	is_team_owner: bool


class NotificationDispatch(ResponseModel):
	"""A duplicate sets `reason` and creates nothing; otherwise the rendered `title` and `body` are set."""

	created: bool
	notification: str | None
	emails_queued: int
	email_attempted: int
	email_failed: int
	reason: str | None = None
	title: str | None = None
	body: str | None = None


class TeamNotification(ResponseModel):
	name: str
	category: str | None
	event_type: str | None
	severity: str | None
	required_cap: str | None
	title: str
	message: str | None
	reference_doctype: str | None
	reference_name: str | None
	action_label: str | None
	action_route: str | None
	creation: datetime
	is_read: int


class NotificationPage(ResponseModel):
	items: list[TeamNotification]
	unread: int
	has_next_page: bool


class NotificationBadge(ResponseModel):
	unread: int


class MarkNotificationReadResponse(ResponseModel):
	ok: bool
	unread: int


class MarkAllNotificationsReadResponse(MarkNotificationReadResponse):
	updated: int
