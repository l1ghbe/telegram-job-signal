import unittest
import urllib.request
import urllib.error
import http.client
from unittest.mock import patch, MagicMock
import portals
import collector


class NetworkRetries(unittest.TestCase):
    def test_partial_response_and_timeout_then_success(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'ok'
        with patch.object(portals.urllib.request, 'urlopen', side_effect=[http.client.IncompleteRead(b'x'), TimeoutError(), response]) as request, patch.object(portals.time, 'sleep'):
            self.assertEqual(portals.request_text(urllib.request.Request('https://justjoin.it/test')), 'ok')
            self.assertEqual(request.call_count, 3)

    def test_rate_limit_is_not_hammered(self):
        error = urllib.error.HTTPError('https://justjoin.it', 429, 'limited', {}, None)
        with patch.object(portals.urllib.request, 'urlopen', side_effect=error) as request, patch.object(portals.time, 'sleep') as sleep:
            with self.assertRaises(urllib.error.HTTPError):
                portals.request_text(urllib.request.Request('https://justjoin.it/test'))
            self.assertEqual(request.call_count, 1)
            sleep.assert_not_called()

    def test_ats_recovers_transient_failure(self):
        with patch.object(collector, 'fetch_once', side_effect=[urllib.error.URLError('network'), ['job']]) as fetch, patch.object(collector.time, 'sleep'):
            self.assertEqual(collector.fetch({}), ['job'])
            self.assertEqual(fetch.call_count, 2)

    def test_persistent_failure_remains_an_error(self):
        with patch.object(collector, 'fetch_once', side_effect=TimeoutError()) as fetch, patch.object(collector.time, 'sleep'):
            with self.assertRaises(TimeoutError):
                collector.fetch({})
            self.assertEqual(fetch.call_count, 3)
