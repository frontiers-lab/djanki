import ipaddress

from django.contrib.auth.models import AbstractUser
from django.db import models


class WikiUser(AbstractUser):
    """Custom wiki user.

    Block state is stored in the related ``Block`` history, not as inline fields.
    ``last_used_ip`` stores the most recently observed authenticated request address
    for autoblock support.
    """

    phone = models.CharField(max_length=20, blank=True)
    real_name = models.CharField(max_length=100, blank=True)
    is_deleted = models.BooleanField(default=False)
    last_used_ip = models.GenericIPAddressField(null=True, blank=True)
    email_confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [
            ("block_user", "Can block users"),
            ("unblock_user", "Can unblock users"),
            ("change_user_rights", "Can change user rights"),
            ("send_email", "Can send email"),
            ("hide_user", "Can hide users from block logs and listings"),
            ("bot", "Is a bot"),
        ]

    @property
    def is_currently_blocked(self) -> bool:
        """Return whether the user has an active block."""
        if not self.pk:
            return False
        from apps.user.models.block import Block

        return Block.active_for(self).exists()

    def record_last_used_ip(self, value: str | None) -> bool:
        """Store a valid request IP when it differs from the previously recorded IP.

        Returns:
            ``True`` when a new address was stored. The request middleware uses
            that signal to derive subsequent-IP autoblocks only when the caller's
            address actually changed, instead of writing on every request.
        """
        if not self.pk or not value:
            return False
        try:
            address = str(ipaddress.ip_address(value))
        except ValueError:
            return False
        if self.last_used_ip != address:
            type(self).objects.filter(pk=self.pk).update(last_used_ip=address)
            self.last_used_ip = address
            return True
        return False
