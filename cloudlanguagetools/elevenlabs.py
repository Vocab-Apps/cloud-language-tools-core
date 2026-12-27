import json
import pprint
import requests
import tempfile
import os
import contextlib
import logging
import urllib.parse
from typing import List

import cloudlanguagetools.service
import cloudlanguagetools.constants
import cloudlanguagetools.options
import cloudlanguagetools.languages
import cloudlanguagetools.ttsvoice
import cloudlanguagetools.translationlanguage
import cloudlanguagetools.transliterationlanguage
import cloudlanguagetools.errors
from cloudlanguagetools.options import AudioFormat

logger = logging.getLogger(__name__)


# elevenlabs v3 requires discrete values for stability
DEFAULT_STABILITY = 0.5
DEFAULT_SIMILARITY_BOOST = 0.75
DEFAULT_STYLE = 0.0
DEFAULT_SPEED = 1.0
DEFAULT_USE_SPEAKER_BOOST = 'false'

GENDER_MAP = {
    'male': cloudlanguagetools.constants.Gender.Male,
    'female': cloudlanguagetools.constants.Gender.Female,
}

VOICE_OPTIONS = {
            'stability' : {
                'type': cloudlanguagetools.options.ParameterType.number.name,
                'min': 0.0,
                'max': 1.0,
                'default': DEFAULT_STABILITY
            },
            'similarity_boost' : {
                'type': cloudlanguagetools.options.ParameterType.number.name,
                'min': 0.0,
                'max': 1.0,
                'default': DEFAULT_SIMILARITY_BOOST
            },
            'style' : {
                'type': cloudlanguagetools.options.ParameterType.number.name,
                'min': 0.0,
                'max': 1.0,
                'default': DEFAULT_STYLE
            },
            'speed' : {
                'type': cloudlanguagetools.options.ParameterType.number.name,
                'min': 0.7,
                'max': 1.2,
                'default': DEFAULT_SPEED
            },
            'use_speaker_boost' : {
                'type': cloudlanguagetools.options.ParameterType.list.name,
                'values': ['true', 'false'],
                'default': 'false'
            },
            'language_code' : {
                'type': cloudlanguagetools.options.ParameterType.text.name,
                'default': ''
            },
            cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: {
                'type': cloudlanguagetools.options.ParameterType.list.name,
                'values': [
                    cloudlanguagetools.options.AudioFormat.mp3.name,
                    cloudlanguagetools.options.AudioFormat.ogg_opus.name,
                    cloudlanguagetools.options.AudioFormat.wav.name
                ],
                'default': cloudlanguagetools.options.AudioFormat.mp3.name
            }
}

MODELS_WITHOUT_SPEED = {'eleven_v3', 'eleven_v4', 'eleven_v4_turbo'}
VOICE_OPTIONS_WITHOUT_SPEED = {name: option for name, option in VOICE_OPTIONS.items() if name != 'speed'}


def get_voice_options(model_id):
    if model_id in MODELS_WITHOUT_SPEED:
        return VOICE_OPTIONS_WITHOUT_SPEED
    return VOICE_OPTIONS


class ElevenLabsVoice(cloudlanguagetools.ttsvoice.TtsVoice):
    def __init__(self, voice_data, language: cloudlanguagetools.languages.AudioLanguage, model_id, model_short_name):
        # pprint.pprint(voice_data)
        self.service = cloudlanguagetools.constants.Service.ElevenLabs
        self.service_fee = cloudlanguagetools.constants.ServiceFee.paid
        self.voice_id = voice_data['voice_id']
        self.model_id = model_id
        self.model_short_name = model_short_name
        self.name = voice_data['name']
        self.gender = GENDER_MAP.get(voice_data['labels']['gender'], cloudlanguagetools.constants.Gender.Male)
        self.audio_language = language

    def get_voice_key(self):
        return {
            'voice_id': self.voice_id,
            'model_id': self.model_id,
            'language': self.audio_language.name
        }

    def get_voice_shortname(self):
        return f'{self.name} ({self.model_short_name})'

    def get_options(self):
        return get_voice_options(self.model_id)

class ElevenLabsService(cloudlanguagetools.service.Service):
    def __init__(self):
        self.service = cloudlanguagetools.constants.Service.ElevenLabs

    def configure(self, config):
        self.api_key = config.api_key.get_secret_value()

    def get_headers(self):
        return {
            "Accept": "application/json",
            "xi-api-key": self.api_key
        }

    def get_request_error(self, response, message):
        # ElevenLabs answers bad request parameters (e.g. a language_code the model
        # doesn't support, or an invalid one such as 'zh-CN' instead of 'zh') with
        # 400 {"detail": {"type": "validation_error", ...}} or a 422. Retrying the
        # same request can't fix that, so report it as a permanent input error.
        if response.status_code in (400, 422):
            return cloudlanguagetools.errors.InputError(f'{self.get_service_name()}: {message}')
        return super().get_request_error(response, message)

    def get_tts_audio(self, text, voice_key, options):
        voice_id = voice_key['voice_id']
        url = f'https://api.elevenlabs.io/v1/text-to-speech/{voice_id}'

        # request 192 kbps mp3 to match the quality of the opus_48000_192 ogg
        # path. This server always uses a paid (Creator-tier or above) account,
        # so there's no need to fall back to 128 kbps for free-tier accounts.
        response_format_parameter, audio_format = self.get_request_audio_format({
            AudioFormat.mp3: 'mp3_44100_192',
            AudioFormat.ogg_opus: 'opus_48000_192',
            AudioFormat.wav: 'pcm_44100'
        }, options, AudioFormat.mp3)

        headers = self.get_headers()
        headers['Accept'] = "audio/mpeg"

        data = {
            "text": text,
            "model_id": voice_key['model_id'],
            "voice_settings": {
                "stability": options.get('stability', DEFAULT_STABILITY),
                "similarity_boost": options.get('similarity_boost', DEFAULT_SIMILARITY_BOOST),
                "style": options.get('style', DEFAULT_STYLE),
                "speed": options.get('speed', DEFAULT_SPEED),
                "use_speaker_boost": options.get('use_speaker_boost', DEFAULT_USE_SPEAKER_BOOST) == 'true'
            }
        }
        
        # Add language_code if provided (only supported by certain models)
        # language_codestring or nullOptional
        # Language code (ISO 639-1) used to enforce a language for the model. Currently only Turbo v2.5 and Flash v2.5 support language enforcement. 
        # For other models, an error will be returned if language code is provided.
        # https://en.wikipedia.org/wiki/List_of_ISO_639_language_codes

        language_code = options.get('language_code', '')
        if language_code:
            data['language_code'] = language_code

        query_params = {
            'output_format': response_format_parameter
        }
        full_url = f'{url}?{urllib.parse.urlencode(query_params)}'

        if audio_format == cloudlanguagetools.options.AudioFormat.wav:
            return cloudlanguagetools.audio_processing.wrap_pcm_data_wave(self.get_tts_audio_base_post_request(full_url, json=data, headers=headers),
                num_channels=1,
                sample_width=2,
                framerate=44100) # pcm_44100 - PCM format (S16LE) with 44.1kHz sample rate.
        # mp3 and ogg_opus are returned directly by the API
        return self.get_tts_audio_base_post_request(full_url, json=data, headers=headers)



    def _get_models_and_voices(self):
        """Common function to retrieve models and filtered voices data."""
        # first, get all models to get list of languages
        url = "https://api.elevenlabs.io/v1/models"
        response = requests.get(url, headers=self.get_headers(), timeout=cloudlanguagetools.constants.RequestTimeout)
        response.raise_for_status()
        model_data = response.json()

        # restrict to models that can do text to speech (elevenlabs introduced voice conversion)
        model_data = [model for model in model_data if model['can_do_text_to_speech']]

        # now, retrieve voice list
        # call elevenlabs API to list TTS voices
        # Note: The category=premade filter doesn't work on the API side, so we filter client-side
        url = "https://api.elevenlabs.io/v1/voices?category=premade"

        response = requests.get(url, headers=self.get_headers(), timeout=cloudlanguagetools.constants.RequestTimeout)
        response.raise_for_status()

        data = response.json()
        
        # Assert that we got all voices without needing pagination
        # According to ElevenLabs API docs, the response includes has_more, next_page_start_after, and page_size fields
        if 'has_more' in data:
            assert data['has_more'] == False, f"ElevenLabs API returned paginated results. has_more={data['has_more']}, we need to implement pagination support"
        
        # Also check if total_count matches the number of voices returned
        if 'total_count' in data and 'voices' in data:
            assert data['total_count'] == len(data['voices']), f"ElevenLabs API: total_count ({data['total_count']}) doesn't match voices returned ({len(data['voices'])})"
        
        # Filter to only include premade voices (API doesn't respect the category parameter)
        filtered_voices = [voice for voice in data['voices'] if voice.get('category') == 'premade']

        return model_data, filtered_voices

    def get_audio_language(self, language_id) -> cloudlanguagetools.languages.AudioLanguage:
        logger.debug(f'processing language_id: {language_id}')
        override_map = {
            'pt': cloudlanguagetools.languages.AudioLanguage.pt_PT,
            'en-uk': cloudlanguagetools.languages.AudioLanguage.en_GB,
            'zh': cloudlanguagetools.languages.AudioLanguage.zh_CN,
            'id': cloudlanguagetools.languages.AudioLanguage.id_ID,
            'as': cloudlanguagetools.languages.AudioLanguage.as_IN, # Assamese
            'is': cloudlanguagetools.languages.AudioLanguage.is_IS, # Icelandic,
            'jv': cloudlanguagetools.languages.AudioLanguage.jv_ID, # Javanese,
            'sr': cloudlanguagetools.languages.AudioLanguage.sr_RS, # Serbian
            'sd': cloudlanguagetools.languages.AudioLanguage.sd_PK, # Sindhi
            'or': cloudlanguagetools.languages.AudioLanguage.or_IN, # Odia ('or' is a python keyword, enum member is or_)
        }
        if language_id in override_map:
            return override_map[language_id]
        # try to reconstruct AudioLanguage
        language_id_components = language_id.split('-')
        if len(language_id_components) != 2:
            language_enum = cloudlanguagetools.languages.Language[language_id]
            audio_language_enum = cloudlanguagetools.languages.AudioLanguageDefaults[language_enum]
            return audio_language_enum
        else:
            # language is in format en-us
            modified_language_id = language_id_components[0] + '_' + language_id_components[1].upper()
            logger.debug(f'modified_language_id: {modified_language_id}')
            audio_language_enum = cloudlanguagetools.languages.AudioLanguage[modified_language_id]
            return audio_language_enum

    def get_tts_voice_list(self) -> List[ElevenLabsVoice]:
        result = []
        
        model_data, filtered_voices = self._get_models_and_voices()

        for model in model_data:
            logger.debug(f'processing voices for model: {pprint.pformat(model)}')
            model_id = model['model_id']
            model_name = model['name']
            model_short_name = model_name.replace('Eleven ', '').strip()
            for language_record in model['languages']:
                try:
                    language_id = language_record['language_id']
                    audio_language_enum = self.get_audio_language(language_id)
                    # Use filtered voices instead of all voices
                    for voice_data in filtered_voices:
                        result.append(ElevenLabsVoice(voice_data, audio_language_enum, model_id, model_short_name))
                except Exception as e:
                    logger.exception(f'ElevenLabs: error {e} processing voice_data: {voice_data}')

        return result


    def get_tts_voice_list_v3(self) -> List[cloudlanguagetools.ttsvoice.TtsVoice_v3]:
        result = []
        
        model_data, filtered_voices = self._get_models_and_voices()

        for model in model_data:
            logger.debug(f'processing voices for model: {pprint.pformat(model)}')
            model_id = model['model_id']
            model_name = model['name']
            model_short_name = model_name.replace('Eleven ', '').strip()
            # for language_record in model['languages']:
            # Use filtered voices instead of all voices
            for voice_data in filtered_voices:
                voice_name = voice_data['name']
                try:
                    audio_language_enum_list = []
                    for language_record in model['languages']:
                        language_id = language_record['language_id']
                        try:
                            audio_language_enum_list.append(self.get_audio_language(language_id))
                        except Exception as e:
                            # don't drop the whole voice because of one unknown language code
                            logger.error(f'ElevenLabs: model {model_id}: cannot map language_id {language_id}: {e}')
                    if len(audio_language_enum_list) == 0:
                        logger.error(f'ElevenLabs: model {model_id}: no mappable languages, skipping voice {voice_name}')
                        continue
                    voice = cloudlanguagetools.ttsvoice.TtsVoice_v3(
                        name=f'{voice_name} ({model_short_name})',
                        voice_key={
                            'voice_id': voice_data['voice_id'],
                            'model_id': model_id,
                        },
                        options=get_voice_options(model_id),
                        service=cloudlanguagetools.constants.Service.ElevenLabs,
                        gender=GENDER_MAP.get(voice_data['labels']['gender'], cloudlanguagetools.constants.Gender.Male),
                        audio_languages=audio_language_enum_list,
                        service_fee=cloudlanguagetools.constants.ServiceFee.paid
                    )
                    result.append(voice)
                except Exception as e:
                    logger.exception(f'ElevenLabs: error processing voice_data: {voice_data}')

        return result

