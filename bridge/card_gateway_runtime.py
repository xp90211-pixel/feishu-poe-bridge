"""Opt-in cards on the existing owner-text runtime and official SDK session.

No second socket, worker, gateway lock, browser or alternate frame decoder.
The inherited text ACK, recovery and close/drain implementation stays in use.
"""
import time

from .attachment_runtime import AttachmentPreviewRuntime
from .card_gateway import CardGateway
from .card_settings_preview import require


class CardOwnerTextRuntime(AttachmentPreviewRuntime):
    def __init__(self, store, catalog, config, transport, *, card_callbacks=False,
                 card_transport=None, card_authorize=None, card_clock=time.time, **timing):
        require(type(card_callbacks) is bool, 'CARD_GATEWAY_FLAG_INVALID')
        super().__init__(store, catalog, config, transport, resource_source=None, owner_text=True, **timing)
        self.card_callbacks = card_callbacks
        self._card_options = dict(enabled=card_callbacks, card_transport=card_transport,
                                  authorize=card_authorize, clock=card_clock)

    def activate(self):
        with self._event_mutex:
            with self._mutex:
                require(self._state == 'PREPARED' and not self._stop.is_set(), 'ATTACHMENT_RUNTIME_NOT_PREPARED')
            if self.card_callbacks and not isinstance(self._gateway, CardGateway):
                self._gateway = CardGateway(self._gateway, **self._card_options)
            super().activate()

    def build_event_handler(self):
        from .feishu import build_event_dispatcher
        return build_event_dispatcher(self.on_sdk_message,
                                      card_callback=self.on_sdk_card if self.card_callbacks else None)

    def _card_callback(self, operation):
        # The same admission lock is drained by the inherited shutdown manager.
        with self._event_mutex:
            with self._mutex:
                require(self.card_callbacks and self._state == 'RUNNING' and not self._stop.is_set(),
                        'ATTACHMENT_RUNTIME_NOT_RUNNING')
            return operation(self._gateway)

    def accept_card(self, payload):
        """Injectable normalized event path; this does not authenticate JSON."""
        return self._card_callback(lambda gateway: gateway.controller.accept(payload))

    def on_sdk_card(self, data):
        try:
            return self._card_callback(lambda gateway: gateway.on_sdk_card(data))
        except Exception:
            # A stopped/failed runtime cannot acknowledge an unapplied action.
            raise RuntimeError('BRIDGE_CARD_EVENT_FAILURE') from None


class CardMixedOwnerRuntime(CardOwnerTextRuntime):
    """Explicit mixed composition; inherits the same admission and close barrier."""
    def __init__(self, store, catalog, config, transport, *, resource_source, card_callbacks=False,
                 card_transport=None, card_authorize=None, card_clock=time.time, **timing):
        require(type(card_callbacks) is bool, 'CARD_GATEWAY_FLAG_INVALID')
        AttachmentPreviewRuntime.__init__(self, store, catalog, config, transport,
                                          resource_source=resource_source, owner_mixed=True, **timing)
        self.card_callbacks = card_callbacks
        self._card_options = dict(enabled=card_callbacks, mixed_cards=card_callbacks, card_transport=card_transport,
                                  authorize=card_authorize, clock=card_clock)
