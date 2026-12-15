import requests
import tempfile
import logging

from pydub import AudioSegment

import cloudlanguagetools.service
import cloudlanguagetools.constants
import cloudlanguagetools.options
import cloudlanguagetools.languages
import cloudlanguagetools.ttsvoice
import cloudlanguagetools.errors
from cloudlanguagetools.options import AudioFormat

logger = logging.getLogger(__name__)

# documentation: https://marketplace.fptcloud.com/en/models/fpt-tts-pro
FPTAI_TTS_URL = 'https://mkp-api.fptcloud.com/v1/audio/speech'
FPTAI_TTS_MODEL = 'FPT.TTS-pro'

# public (unauthenticated) marketplace API behind the model page. default_config.voices holds
# the model's voice list, see get_marketplace_voice_options()
FPTAI_MARKETPLACE_MODEL_URL = 'https://marketplace-api.fptcloud.com/api/v2/portal/models/fpt-tts-pro'

# the marketplace docs say 0.25-4.0 (the OpenAI range), but the API rejects anything above 2.0
# with "Invalid speed value. Must be float number between 0.5 and 2.0". It still accepts
# 0.25-0.5 today, but we stick to the range the API's own error message promises.
FPTAI_VOICE_SPEED_DEFAULT = 1.0
FPTAI_VOICE_SPEED_MIN = 0.5
FPTAI_VOICE_SPEED_MAX = 2.0

# region labels used by the marketplace voice list -> region shown in the voice name
FPTAI_REGIONS = {
    'North': 'miền Bắc',
    'South': 'miền Nam',
}


def get_marketplace_voice_options():
    """Voice list published by the FPT marketplace for FPT.TTS-pro, as a list of
    {'label': 'Viet Khoa · North · Male', 'value': 'fci_vietkhoa'}."""
    response = requests.get(FPTAI_MARKETPLACE_MODEL_URL, timeout=cloudlanguagetools.constants.RequestTimeout)
    response.raise_for_status()
    return response.json()['data']['default_config']['voices']['options']


class FptAiVoice(cloudlanguagetools.ttsvoice.TtsVoice):
    def __init__(self, audio_language, voice_id, name, gender, region):
        self.service = cloudlanguagetools.constants.Service.FptAi
        self.service_fee = cloudlanguagetools.constants.ServiceFee.paid
        self.audio_language = audio_language
        self.voice_id = voice_id
        self.name = name
        self.gender = gender
        self.region = region

    def get_voice_key(self):
        return {
            'voice_id': self.voice_id
        }

    def get_voice_shortname(self):
        return f'{self.name} ({self.region})'

    def get_options(self):
        return {
            'speed' : {
                'type': 'number',
                'min': FPTAI_VOICE_SPEED_MIN,
                'max': FPTAI_VOICE_SPEED_MAX,
                'default': FPTAI_VOICE_SPEED_DEFAULT
            },
            cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: {
                'type': cloudlanguagetools.options.ParameterType.list.name,
                'values': [
                    AudioFormat.mp3.name,
                    AudioFormat.wav.name,
                    AudioFormat.ogg_opus.name
                ],
                'default': AudioFormat.mp3.name
            }
        }


class FptAiService(cloudlanguagetools.service.Service):
    def __init__(self):
        pass

    def configure(self, config):
        self.api_key = config.api_key.get_secret_value()

    def get_translation(self, text, from_language_key, to_language_key):
        raise cloudlanguagetools.errors.RequestError('not supported')

    def get_tts_audio(self, text, voice_key, options):
        audio_format_name = options.get(cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER, AudioFormat.mp3.name)
        # formats not offered in get_options() fall back to mp3
        audio_format = {
            AudioFormat.wav.name: AudioFormat.wav,
            AudioFormat.ogg_opus.name: AudioFormat.ogg_opus,
        }.get(audio_format_name, AudioFormat.mp3)

        # mp3 and wav are returned as requested, ogg_opus is transcoded locally from wav
        response_format = 'mp3' if audio_format == AudioFormat.mp3 else 'wav'

        data = {
            'model': FPTAI_TTS_MODEL,
            'input': text,
            'voice': voice_key['voice_id'],
            'response_format': response_format,
        }
        speed = options.get('speed', FPTAI_VOICE_SPEED_DEFAULT)
        if speed != FPTAI_VOICE_SPEED_DEFAULT:
            data['speed'] = speed

        headers = {
            'Authorization': f'Bearer {self.api_key}',
            'Content-Type': 'application/json'
        }

        response = requests.post(FPTAI_TTS_URL, headers=headers, json=data,
            timeout=cloudlanguagetools.constants.RequestTimeout)

        if response.status_code != 200:
            error_message = f'could not retrieve FPT.AI audio: {response.status_code} {response.content}'
            raise cloudlanguagetools.errors.RequestError(error_message)

        if audio_format == AudioFormat.ogg_opus:
            with tempfile.NamedTemporaryFile(prefix='cloudlanguagetools_fptai_', suffix='.wav') as wav_temp_file:
                wav_temp_file.write(response.content)
                wav_temp_file.flush()
                audio_segment = AudioSegment.from_wav(wav_temp_file.name)
            output_temp_file = tempfile.NamedTemporaryFile(prefix='cloudlanguagetools_fptai_', suffix='.ogg')
            audio_segment.export(output_temp_file.name, format='ogg', codec='libopus')
            return output_temp_file

        output_temp_file = tempfile.NamedTemporaryFile(prefix='cloudlanguagetools_fptai_', suffix=f'.{response_format}')
        output_temp_file.write(response.content)
        output_temp_file.flush()
        # callers stream the returned file object (e.g. Django's FileResponse), so it has to be
        # positioned at the start, otherwise they read 0 bytes
        output_temp_file.seek(0)
        return output_temp_file

    def get_tts_voice_list(self):
        # matches the marketplace voice list for FPT.TTS-pro, see get_marketplace_voice_options()
        # and tests/test_fptai.py, which fails when that list changes
        vi_VN = cloudlanguagetools.languages.AudioLanguage.vi_VN
        Male = cloudlanguagetools.constants.Gender.Male
        Female = cloudlanguagetools.constants.Gender.Female
        return [
            FptAiVoice(vi_VN, 'fci_vietkhoa', 'Viet Khoa', Male, FPTAI_REGIONS['North']),
            FptAiVoice(vi_VN, 'fci_xuantoan', 'Xuan Toan', Male, FPTAI_REGIONS['South']),
            FptAiVoice(vi_VN, 'fci_phuongan', 'Phuong An', Female, FPTAI_REGIONS['South']),
            FptAiVoice(vi_VN, 'std_banmai', 'Ban Mai', Female, FPTAI_REGIONS['North']),
            FptAiVoice(vi_VN, 'std_quanganh', 'Quang Anh', Male, FPTAI_REGIONS['North']),
        ]

    def get_translation_language_list(self):
        return []

    def get_transliteration_language_list(self):
        return []
