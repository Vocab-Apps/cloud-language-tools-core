import os
import sys
import io
import wave
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import magic
import pydub
import cloudlanguagetools.fptai
import cloudlanguagetools.configuration
import cloudlanguagetools.constants
import cloudlanguagetools.languages
import cloudlanguagetools.errors


def build_wav_bytes(duration_seconds=0.2, sample_rate=24000):
    """Build a short silent 16-bit mono WAV."""
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(b'\x00\x00' * int(duration_seconds * sample_rate))
    return buffer.getvalue()


def build_mp3_bytes():
    buffer = io.BytesIO()
    pydub.AudioSegment.from_wav(io.BytesIO(build_wav_bytes())).export(buffer, format='mp3')
    return buffer.getvalue()


def build_ogg_opus_bytes():
    buffer = io.BytesIO()
    pydub.AudioSegment.from_wav(io.BytesIO(build_wav_bytes())).export(buffer, format='ogg', codec='libopus')
    return buffer.getvalue()


def build_response(status_code, content):
    response = MagicMock()
    response.status_code = status_code
    response.content = content
    return response


class TestFptAiVoiceList(unittest.TestCase):
    def test_voice_list_matches_marketplace(self):
        # calls the public FPT marketplace API (no key needed). Fails when FPT changes the
        # FPT.TTS-pro voice list: update FptAiService.get_tts_voice_list() accordingly.
        # pytest tests/test_fptai.py -k test_voice_list_matches_marketplace
        marketplace_voices = {}
        for option in cloudlanguagetools.fptai.get_marketplace_voice_options():
            name, region, gender = [x.strip() for x in option['label'].split('·')]
            marketplace_voices[option['value']] = {
                'name': name,
                'region': cloudlanguagetools.fptai.FPTAI_REGIONS[region],
                'gender': cloudlanguagetools.constants.Gender[gender],
            }

        service = cloudlanguagetools.fptai.FptAiService()
        our_voices = {
            voice.voice_id: {'name': voice.name, 'region': voice.region, 'gender': voice.gender}
            for voice in service.get_tts_voice_list()
        }

        self.assertEqual(marketplace_voices, our_voices)

    def test_voices_are_vietnamese(self):
        service = cloudlanguagetools.fptai.FptAiService()
        for voice in service.get_tts_voice_list():
            self.assertEqual(voice.audio_language, cloudlanguagetools.languages.AudioLanguage.vi_VN)
            self.assertEqual(voice.service, cloudlanguagetools.constants.Service.FptAi)


class TestFptAiTts(unittest.TestCase):
    def setUp(self):
        self.service = cloudlanguagetools.fptai.FptAiService()
        self.service.configure(cloudlanguagetools.configuration.FptAiConfig(api_key='test_key'))
        self.voice_key = {'voice_id': 'fci_vietkhoa'}

    def get_tts_audio(self, options, response):
        with patch('cloudlanguagetools.fptai.requests.post', return_value=response) as mock_post:
            audio_temp_file = self.service.get_tts_audio('xin chào', self.voice_key, options)
        return audio_temp_file, mock_post

    def test_request_mp3_default(self):
        audio_temp_file, mock_post = self.get_tts_audio({}, build_response(200, build_mp3_bytes()))
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], 'https://mkp-api.fptcloud.com/v1/audio/speech')
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer test_key')
        self.assertEqual(kwargs['json'], {
            'model': 'FPT.TTS-pro',
            'input': 'xin chào',
            'voice': 'fci_vietkhoa',
            'response_format': 'mp3',
        })
        self.assertTrue(audio_temp_file.name.endswith('.mp3'))
        self.assertIn('MPEG', magic.from_file(audio_temp_file.name))

    def test_request_speed(self):
        _, mock_post = self.get_tts_audio({'speed': 0.5}, build_response(200, build_mp3_bytes()))
        self.assertEqual(mock_post.call_args.kwargs['json']['speed'], 0.5)

    def test_request_wav(self):
        audio_temp_file, mock_post = self.get_tts_audio({'format': 'wav'}, build_response(200, build_wav_bytes()))
        self.assertEqual(mock_post.call_args.kwargs['json']['response_format'], 'wav')
        self.assertTrue(audio_temp_file.name.endswith('.wav'))
        self.assertIn('WAVE', magic.from_file(audio_temp_file.name))

    def test_request_ogg_opus(self):
        # FPT returns Ogg Opus natively for response_format 'opus', no local transcoding
        audio_temp_file, mock_post = self.get_tts_audio({'format': 'ogg_opus'}, build_response(200, build_ogg_opus_bytes()))
        self.assertEqual(mock_post.call_args.kwargs['json']['response_format'], 'opus')
        self.assertTrue(audio_temp_file.name.endswith('.ogg'))
        self.assertIn('Opus', magic.from_file(audio_temp_file.name))

    def test_unsupported_format_falls_back_to_mp3(self):
        audio_temp_file, mock_post = self.get_tts_audio({'format': 'ogg_vorbis'}, build_response(200, build_mp3_bytes()))
        self.assertEqual(mock_post.call_args.kwargs['json']['response_format'], 'mp3')
        self.assertTrue(audio_temp_file.name.endswith('.mp3'))

    def test_returned_file_is_readable(self):
        # callers stream the returned file object (Django's FileResponse in vocabai), so reading
        # it must return the audio, not 0 bytes because it's positioned at the end
        # pytest tests/test_fptai.py -k test_returned_file_is_readable
        for options, content in [
            ({}, build_mp3_bytes()),
            ({'format': 'wav'}, build_wav_bytes()),
            ({'format': 'ogg_opus'}, build_ogg_opus_bytes()),
        ]:
            with self.subTest(options=options):
                audio_temp_file, _ = self.get_tts_audio(options, build_response(200, content))
                data = audio_temp_file.read()
                self.assertGreater(len(data), 0)
                with open(audio_temp_file.name, 'rb') as f:
                    self.assertEqual(data, f.read())

    def test_error_response(self):
        response = build_response(403, b'{"description":"Model \'FPT.TTS-pro\' is not allowed for this API key."}')
        with patch('cloudlanguagetools.fptai.requests.post', return_value=response):
            with self.assertRaises(cloudlanguagetools.errors.RequestError) as context:
                self.service.get_tts_audio('xin chào', self.voice_key, {})
        self.assertIn('not allowed', str(context.exception))


if __name__ == '__main__':
    unittest.main()
