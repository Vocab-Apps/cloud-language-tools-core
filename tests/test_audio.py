import unittest
import logging
import random
import requests
import re
import sys
import os
import time
import magic
import pytest
import json
import time
import pprint
import functools
import tempfile
import backoff
import pydub

import audio_utils

CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE = os.environ.get('CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE', 'no') == 'yes'

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import cloudlanguagetools
import cloudlanguagetools.servicemanager
import cloudlanguagetools.encryption
import cloudlanguagetools.options
import cloudlanguagetools.errors
from cloudlanguagetools.languages import Language
from cloudlanguagetools.languages import AudioLanguage
from cloudlanguagetools.constants import Service

logger = logging.getLogger(__name__)

def get_manager():
    manager = cloudlanguagetools.servicemanager.ServiceManager(cloudlanguagetools.encryption.load_configuration())

    return manager

BACKOFF_MAX_TIME=90

def skip_unreliable_clt_test():
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            if not CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE:
                pytest.skip(f'you must set CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE=yes')
            return func(*args, **kwargs)
        return wrapper
    return decorator




@backoff.on_exception(backoff.expo,
                      requests.exceptions.RequestException,
                      max_time=BACKOFF_MAX_TIME)
def get_tts_voice_list_json_with_retry(manager):
    return manager.get_tts_voice_list_json()

@backoff.on_exception(backoff.expo,
                      requests.exceptions.RequestException, 
                      max_time=BACKOFF_MAX_TIME)
def get_tts_voice_list_v3_with_retry(manager):
    return manager.get_tts_voice_list_v3()

class TestAudio(unittest.TestCase):

    ENGLISH_INPUT_TEXT = 'This is the best restaurant in town.'
    FRENCH_INPUT_TEXT = 'Bonjour'
    SPANISH_INPUT_TEXT = 'Hola'
    JAPANESE_INPUT_TEXT = 'すみません'
    CHINESE_INPUT_TEXT = '你好'
    CHINESE_INPUT_TEXT_2 = '信用卡'
    KOREAN_INPUT_TEXT = '안녕하세요'

    @classmethod
    def setUpClass(cls):
        cls.manager = get_manager()
        cls.language_list = cls.manager.get_language_list()
        cls.voice_list = get_tts_voice_list_json_with_retry(cls.manager)
        cls.voice_list_v3 = get_tts_voice_list_v3_with_retry(cls.manager)
        
        import http.client as http_client                            
        http_client.HTTPConnection.debuglevel = 1
        requests_log = logging.getLogger("requests.packages.urllib3")
        requests_log.setLevel(logging.DEBUG)
        requests_log.propagate = True



    def get_voice_list_for_language(self, language):
        subset = [x for x in self.voice_list if x['language_code'] == language.name]
        return subset

    def get_voice_list_service_audio_language(self, service, audio_language):
        subset = [x for x in self.voice_list if x['audio_language_code'] == audio_language.name and x['service'] == service.name]
        return subset        

    def get_voice_list_service_audio_language_v3(self, service, audio_language):
        subset = [x for x in self.voice_list_v3 if audio_language in x.audio_languages and x.service == service]
        return subset                

    def get_voice_by_service_and_name(self, service: Service, voice_name) -> cloudlanguagetools.ttsvoice.TtsVoice_v3:
        subset = [x for x in self.voice_list_v3 if voice_name in x.name and x.service == service]
        num_voices = len(subset)
        self.assertEqual(num_voices, 1, msg=f'found {num_voices} voices for {service} and {voice_name}, expected 1')
        return subset[0]

    def get_voice_by_lambda(self, service: Service, filter_func, assert_unique=True):
        service_voices = [x for x in self.voice_list_v3 if x.service == service]
        subset = [x for x in service_voices if filter_func(x)]
        if assert_unique:
            self.assertEqual(len(subset), 1, pprint.pformat(subset))
        return subset[0]

    def verify_voice(self, voice, text, recognition_language):
        return self.verify_voice_internal(voice['voice_key'], voice['service'], text, recognition_language)

    def verify_voice_v3(self, voice, text, recognition_language):
        voice_key = voice.voice_key
        voice_service = voice.service.name
        return self.verify_voice_internal(voice_key, voice_service, text, recognition_language)

    @backoff.on_exception(backoff.expo,
                        cloudlanguagetools.errors.TransientError,
                        max_time=BACKOFF_MAX_TIME)
    def get_tts_audio_with_retry(self, text, voice_service, voice_key, options=None):
        if options is None:
            options = {}
        try:
            audio_temp_file = self.manager.get_tts_audio(text, voice_service, voice_key, options)
            return audio_temp_file
        except cloudlanguagetools.errors.RateLimitRetryAfterError as e:
            # Handle rate limit with server-specified wait time
            logger.info(f"Rate limited. Waiting {e.retry_after} seconds as requested by server")
            time.sleep(e.retry_after)
            # Retry once after waiting
            return self.manager.get_tts_audio(text, voice_service, voice_key, options)

    def verify_voice_internal(self, voice_key, voice_service, text, recognition_language):

        audio_temp_file = self.get_tts_audio_with_retry(text, voice_service, voice_key)

        # check file format
        is_mp3 = audio_utils.is_mp3_format(audio_temp_file.name)
        if not is_mp3:
            mime_type = magic.from_file(audio_temp_file.name)
            logger.error(f'found mime type: {mime_type}')
            # dump file to console
            f = open(audio_temp_file.name, "r")
            print(f.read())

        self.assertTrue(is_mp3)

        audio_format = cloudlanguagetools.options.AudioFormat.mp3

        self.recognize_and_verify_text(audio_temp_file, text, recognition_language, audio_format)


    def recognize_and_verify_text(self, 
                audio_temp_file: tempfile.NamedTemporaryFile, 
                expected_text: str,
                recognition_language: str,
                audio_format: cloudlanguagetools.options.AudioFormat):
        # recognize text
        # ==============
        sanitized_expected_text = audio_utils.sanitize_recognized_text(expected_text)
        # first, try openwhisper
        logger.info(f'attempting to recognize text using OpenAI. expected text: {sanitized_expected_text}')
        audio_text_openai = audio_utils.speech_to_text_openai(self.manager, audio_temp_file, audio_format)
        sanitized_openai_text = audio_utils.sanitize_recognized_text(audio_text_openai)
        if sanitized_expected_text == sanitized_openai_text:
            # openai text matches
            logger.info(f'found a match on OpenAI with {sanitized_openai_text}=={sanitized_expected_text}')
            return
        else:
            logger.warning(f'failed to recognize text using OpenAI. expected text: {sanitized_expected_text} got: {sanitized_openai_text}')

        # second, try azure
        logger.info(f'attempting to recognize text using Azure. expected text: {sanitized_expected_text}')
        audio_text = audio_utils.speech_to_text_azure_wav(self.manager, audio_temp_file, recognition_language, audio_format)
        sanitized_azure_text = audio_utils.sanitize_recognized_text(audio_text)
        self.assertEqual(sanitized_expected_text, sanitized_azure_text)

    def verify_service_audio_language(self, text, service, audio_language, recognition_language):
        """Legacy version using voice_list"""
        # logging.info(f'verify_service_audio: service: {service} audio_language: {audio_language}')
        voices = self.get_voice_list_service_audio_language(service, audio_language)
        self.assertGreaterEqual(len(voices), 1, f'at least one voice for service {service}, language {audio_language}')

        if service == Service.Google:
            # exclude Journey voices, they don't use the standard interface
            voices = [x for x in voices if 'Journey' not in x['voice_name']]

        # pick 3 random voices
        max_voices = 3
        if len(voices) > max_voices:
            voices = random.sample(voices, max_voices)
        for voice in voices:
            self.verify_voice(voice, text, recognition_language)

    def verify_service_audio_language_v3(self, text, service, audio_language, recognition_language):
        # logging.info(f'verify_service_audio: service: {service} audio_language: {audio_language}')
        voices = self.get_voice_list_service_audio_language_v3(service, audio_language)
        self.assertGreaterEqual(len(voices), 1, f'at least one voice for service {service}, language {audio_language}')

        # pick 3 random voices
        max_voices = 3
        if len(voices) > max_voices:
            voices = random.sample(voices, max_voices)
        for voice in voices:
            self.verify_voice_v3(voice, text, recognition_language)

    def verify_service_japanese(self, service: Service):
        source_text = self.JAPANESE_INPUT_TEXT
        self.verify_service_audio_language(source_text, service, AudioLanguage.ja_JP, 'ja-JP')

    def verify_service_chinese(self, service: Service):
        source_text = self.CHINESE_INPUT_TEXT
        self.verify_service_audio_language(source_text, service, AudioLanguage.zh_CN, 'zh-CN')

    def verify_service_korean(self, service: Service):
        source_text = self.KOREAN_INPUT_TEXT
        self.verify_service_audio_language(source_text, service, AudioLanguage.ko_KR, 'ko-KR')

    def test_voice_list_v3(self):
        # pytest tests/test_audio.py -k test_voice_list_v3
        voice_list_v3 = self.voice_list_v3
        # there should be more than 1000 voices in total
        self.assertTrue(len(voice_list_v3) > 1000)

        # check Azure voices
        # ==================

        # search for some particular voices
        azure_voices = [x for x in voice_list_v3 if x.service == Service.Azure]
        mandarin_azure_voices = [x for x in azure_voices if AudioLanguage.zh_CN in x.audio_languages]
        self.assertTrue(len(mandarin_azure_voices) > 10)

        single, multilingual = self.get_azure_xiaochen_voices()
        self.assertEqual(single.audio_languages, [AudioLanguage.zh_CN])
        self.assertIn(AudioLanguage.zh_CN, multilingual.audio_languages)
        self.assertIn(AudioLanguage.fr_FR, multilingual.audio_languages)

        # check OpenAI voices
        # ===================
        openai_voices = [x for x in voice_list_v3 if x.service == Service.OpenAI]
        self.assertTrue(len(openai_voices) >= 6)
        # choose random voice
        openai_voice = random.choice(openai_voices)
        self.assertTrue(len(openai_voice.audio_languages) >= 57) # at least 57 locales supportedn

        # check ElevenLabs voices
        # =======================
        elevenlabs_voices = [x for x in voice_list_v3 if x.service == Service.ElevenLabs]
        self.assertTrue(len(elevenlabs_voices) >= 15)
        mandarin_elevenlabs_voices = [x for x in elevenlabs_voices if AudioLanguage.zh_CN in x.audio_languages]
        self.assertTrue(len(mandarin_elevenlabs_voices) > 10)


    def test_french_google(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Google, AudioLanguage.fr_FR, 'fr-FR')

    def test_french_azure(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Azure, AudioLanguage.fr_FR, 'fr-FR')

    def test_french_watson(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Watson, AudioLanguage.fr_FR, 'fr-FR')

    def test_french_vocalware(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.VocalWare, AudioLanguage.fr_FR, 'fr-FR')        

    def test_english_amazon(self):
        source_text = 'I am not interested.'
        self.verify_service_audio_language(source_text, Service.Amazon, AudioLanguage.en_GB, 'en-GB')

    def test_french_amazon(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Amazon, AudioLanguage.fr_FR, 'fr-FR')        

    def test_mandarin_google(self):
        source_text = self.CHINESE_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Google, AudioLanguage.zh_CN, 'zh-CN')

    def test_mandarin_azure(self):
        source_text = self.CHINESE_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Azure, AudioLanguage.zh_CN, 'zh-CN') 

    def test_azure_standard_voice_deprecated(self):
        # standard voices should raise an error
        service = "Azure"
        source_text = "流暢"
        voice_key= {
            "name": "Microsoft Server Speech Text to Speech Voice (ja-JP, HarukaRUS)"
        }
        options = {} 

        with self.assertRaises(cloudlanguagetools.errors.RequestError) as cm:
            self.manager.get_tts_audio(source_text, service, voice_key, options)

        # self.assertEqual(str(cm.exception), 'Azure Standard voices are not supported anymore, please switch to Neural voices.')
        self.assertIn('Unsupported', str(cm.exception))

    def get_azure_xiaochen_voices(self):
        def find_voice(name):
            keys = {
                f'zh-CN-{name}',
                f'Microsoft Server Speech Text to Speech Voice (zh-CN, {name})',
            }
            return self.get_voice_by_lambda(Service.Azure, lambda voice: voice.voice_key['name'] in keys)

        return find_voice('XiaochenNeural'), find_voice('XiaochenMultilingualNeural')

    def test_mandarin_azure_xiaochen_multilingual(self):
        xiaochen_single_language, xiaochen_multilingual = self.get_azure_xiaochen_voices()

        # check that single language voice can generate chinese
        self.verify_voice_v3(xiaochen_single_language, self.CHINESE_INPUT_TEXT, 'zh-CN')

        # check that multilingual voice can generate chinese and french
        self.verify_voice_v3(xiaochen_multilingual, self.CHINESE_INPUT_TEXT, 'zh-CN')
        self.verify_voice_v3(xiaochen_multilingual, self.FRENCH_INPUT_TEXT, 'fr-FR')

    def test_openai_multilingual_v3(self):
        # get random voice
        openai_voices = [x for x in self.voice_list_v3 if x.service == Service.OpenAI]
        selected_voice = random.choice(openai_voices)

        source_text = 'This is the best restaurant in town.'
        self.verify_voice_v3(selected_voice, source_text, 'en-US')

        source_text = self.CHINESE_INPUT_TEXT
        self.verify_voice_v3(selected_voice, source_text, 'zh-CN')

    def test_elevenlabs_multilingual_v3(self):
        # get random voice
        elevenlabs_voices = [x for x in self.voice_list_v3 if x.service == Service.ElevenLabs]
        selected_voice = random.choice(elevenlabs_voices)

        source_text = 'This is the best restaurant in town.'
        self.verify_voice_v3(selected_voice, source_text, 'en-US')

        # chinese seems to be unreliable
        # source_text = self.CHINESE_INPUT_TEXT
        # self.verify_voice_v3(selected_voice, source_text, 'zh-CN')

        source_text = self.FRENCH_INPUT_TEXT
        self.verify_voice_v3(selected_voice, source_text, 'fr-FR')

    def test_elevenlabs_v4_voices_present(self):
        # the v4 models have language codes (kam, sn, wo) which used to be unmapped,
        # which caused every v4 voice to be dropped from the voice list
        v4_voices = [x for x in self.voice_list_v3
                     if x.service == Service.ElevenLabs and x.voice_key['model_id'] == 'eleven_v4']
        v4_turbo_voices = [x for x in self.voice_list_v3
                           if x.service == Service.ElevenLabs and x.voice_key['model_id'] == 'eleven_v4_turbo']
        self.assertGreater(len(v4_voices), 0)
        self.assertGreater(len(v4_turbo_voices), 0)

        selected_voice = v4_voices[0]
        self.assertIn(AudioLanguage.sn_ZW, selected_voice.audio_languages)
        self.assertIn(AudioLanguage.wo_SN, selected_voice.audio_languages)
        self.assertIn(AudioLanguage.kam_KE, selected_voice.audio_languages)

        source_text = 'This is the best restaurant in town.'
        self.verify_voice_v3(selected_voice, source_text, 'en-US')


    @pytest.mark.skip('watson does not support chinese anymore')
    def test_mandarin_watson(self):
        # pytest tests/test_audio.py -s --log-cli-level=DEBUG -k test_mandarin_watson
        source_text = '老人家'
        self.verify_service_audio_language(source_text, Service.Watson, AudioLanguage.zh_CN, 'zh-CN')

    def test_mandarin_amazon(self):
        source_text = '老人家'
        self.verify_service_audio_language(source_text, Service.Amazon, AudioLanguage.zh_CN, 'zh-CN')

    def test_mandarin_cereproc(self):
        # pytest test_audio.py -k test_mandarin_cereproc
        source_text = '老人家'
        self.verify_service_audio_language(source_text, Service.CereProc, AudioLanguage.zh_CN, 'zh-CN')

    def test_mandarin_alibaba(self):
        # pytest test_audio.py -k test_mandarin_alibaba
        source_text = '老人家'
        self.verify_service_audio_language_v3(source_text, Service.Alibaba, AudioLanguage.zh_CN, 'zh-CN')

    def test_english_alibaba(self):
        # pytest test_audio.py -k test_english_alibaba
        source_text = 'I am not interested.'
        self.verify_service_audio_language_v3(source_text, Service.Alibaba, AudioLanguage.en_GB, 'en-GB')

    @skip_unreliable_clt_test()
    def test_mandarin_vocalware(self):
        # pytest test_audio.py -k test_mandarin_vocalware
        
        source_text = '你好'
        self.verify_service_audio_language(source_text, Service.VocalWare, AudioLanguage.zh_CN, 'zh-CN')

    def test_cantonese_google(self):
        cantonese_voices = self.get_voice_list_service_audio_language(Service.Google, AudioLanguage.zh_HK)
        voices = [voice for voice in cantonese_voices if voice['voice_key']['name'] == 'yue-HK-Standard-A']
        self.assertEqual(len(voices), 1, 'Expected one Google yue-HK-Standard-A voice')
        self.verify_voice(voices[0], '今天的天氣預報', 'zh-HK')

    def test_cantonese_azure(self):
        source_text = '天氣預報'
        self.verify_service_audio_language(source_text, Service.Azure, AudioLanguage.zh_HK, 'zh-HK')

    def test_cantonese_simplified_azure(self):
        source_text = '天氣預報'
        self.verify_service_audio_language(source_text, Service.Azure, AudioLanguage.yue_CN, 'zh-HK')        

    def test_korean_naver(self):
        # pytest test_audio.py -k test_korean_naver
        source_text = self.KOREAN_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Naver, AudioLanguage.ko_KR, 'ko-KR')

    def test_japanese_naver(self):
        # pytest test_audio.py -k test_japanese_naver
        source_text = self.JAPANESE_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.Naver, AudioLanguage.ja_JP, 'ja-JP')

    def test_japanese_naver_error(self):
        # pytest test_audio.py -k test_japanese_naver_error

        source_text = '瑩'
        service = 'Naver'
        voice_key = {"name": "ntomoko"}
        options = {}

        self.assertRaises(cloudlanguagetools.errors.InputError,
                          self.manager.get_tts_audio,
                          source_text, service, voice_key, options )


    def test_vietnamese_fptai(self):
        # pytest test_audio.py -k test_vietnamese_fptai
        source_text = 'thì giá là bao nhiêu'
        self.verify_service_audio_language(source_text, Service.FptAi, AudioLanguage.vi_VN, 'vi-VN')

    def test_english_naver(self):
        # pytest test_audio.py -k test_english_naver
        source_text = 'this is the first sentence'
        # source_text = 'hello'
        self.verify_service_audio_language(source_text, Service.Naver, AudioLanguage.en_US, 'en-US')

    def test_english_vocalware(self):
        # pytest test_audio.py -k test_english_vocalware
        source_text = 'this is the first sentence'
        # source_text = 'hello'
        self.verify_service_audio_language(source_text, Service.VocalWare, AudioLanguage.en_US, 'en-US')


    def test_ssml_english_google(self):
        # pytest tests/test_audio.py -k test_ssml_english_google
        if not CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE:
            pytest.skip('you must set CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE=yes')

        source_text = 'hello <break time="50ms"/>world'
        self.verify_service_audio_language(source_text, Service.Google, AudioLanguage.en_US, 'en-US')

    @skip_unreliable_clt_test()
    def test_ssml_english_azure(self):
        # pytest tests/test_audio.py -k test_ssml_english_azure
        source_text = 'hello <break time="200ms"/>world'
        self.verify_service_audio_language(source_text, Service.Azure, AudioLanguage.en_US, 'en-US')

    def test_ssml_english_amazon(self):
        # pytest test_audio.py -k test_ssml_english_amazon

        us_standard_neural_voices = [x for x in self.voice_list_v3 if 
                  x.service == Service.Amazon and
                  x.voice_key['engine'] in ['standard', 'neural'] and 
            AudioLanguage.en_US in x.audio_languages]

        # choose random voice from standard_neural_voices
        standard_neural_voice = random.choice(us_standard_neural_voices)
        source_text = 'hello <break time="200ms"/>world'
        self.verify_voice_v3(standard_neural_voice, source_text, 'en-US')


    @skip_unreliable_clt_test()
    def test_ssml_english_watson(self):
        # pytest test_audio.py -k test_ssml_english_watson
        source_text = 'hello <break time="200ms"/>world'
        self.verify_service_audio_language(source_text, Service.Watson, AudioLanguage.en_US, 'en-US')

    def test_ssml_english_cereproc(self):
        # pytest test_audio.py -k test_ssml_english_cereproc
        if not CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE:
            pytest.skip('you must set CLOUDLANGUAGETOOLS_CORE_TEST_UNRELIABLE=yes')

        source_text = 'hello <break time="200ms"/>my friends'
        self.verify_service_audio_language(source_text, Service.CereProc, AudioLanguage.en_GB, 'en-GB')

    def test_english_forvo(self):
        # pytest test_audio.py -k test_english_forvo
        source_text = 'absolutely'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.en_US, 'en-US')

    @pytest.mark.skip('not stable')
    def test_english_cereproc(self):
        # pytest test_audio.py -rPP -k test_english_cereproc
        source_text = 'absolutely'
        self.verify_service_audio_language(source_text, Service.CereProc, AudioLanguage.en_GB, 'en-GB')

    def test_english_forvo_preferred_user(self):
        # pytest test_audio.py -rPP -k test_english_forvo_preferred_user
        source_text = 'vehicle'
        service = 'Forvo'
        voice_key = {
            "country_code": "ANY",
            "language_code": "en",
            'preferred_user': 'lizchiu'
        }        
        options = {}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'en-GB')
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))

    def test_french_forvo(self):
        # pytest test_audio.py -k test_french_forvo
        source_text = 'absolument'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.fr_FR, 'fr-FR')

    def test_portugal_portuguese_forvo(self):
        # pytest test_audio.py -k test_brazilian_portuguese_forvo
        source_text = 'obrigado'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.pt_PT, 'pt-PT')

    def test_brazilian_portuguese_forvo(self):
        # pytest test_audio.py -k test_brazilian_portuguese_forvo
        source_text = 'obrigado'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.pt_BR, 'pt-BR')

    @pytest.mark.skip(reason="wait for clarification on github")
    def test_egyptian_arabic_forvo(self):
        # https://github.com/Vocab-Apps/anki-hyper-tts/issues/245
        source_text = 'باب'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.ar_EG, 'ar-EG')

    @pytest.mark.skip(reason="recognition doesn't work for bengali, but bn-ANY voice should be OK")
    def test_bengali_any_country_forvo(self):
        # https://github.com/Vocab-Apps/anki-hyper-tts/issues/223
        source_text = 'কলকাতা'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.bn_ANY, 'bn-IN')

    def test_mandarin_forvo(self):
        # pytest tests/test_audio.py -k test_mandarin_forvo
        source_text = '你好'
        self.verify_service_audio_language(source_text, Service.Forvo, AudioLanguage.zh_CN, 'zh-CN')

    def test_french_cereproc(self):
        # pytest test_audio.py -k test_french_cereproc
        source_text = 'absolument'
        self.verify_service_audio_language(source_text, Service.CereProc, AudioLanguage.fr_FR, 'fr-FR')

    def test_french_forvo_not_found(self):
        # pytest test_audio.py -k test_french_forvo_not_found
        source_text = 'wordnotfound'
        self.assertRaises(cloudlanguagetools.errors.NotFoundError, self.verify_service_audio_language, source_text, Service.Forvo, AudioLanguage.fr_FR, 'fr-FR')

    @pytest.mark.skip(reason="voicen service has disappeared")
    def test_russian_voicen(self):
        # pytest test_audio.py -k test_russian_voicen
        source_text = 'улица'
        self.verify_service_audio_language(source_text, Service.Voicen, AudioLanguage.ru_RU, 'ru-RU')

    @pytest.mark.skip(reason="voicen service has disappeared")
    def test_turkish_voicen(self):
        # pytest test_audio.py -k test_turkish_voicen
        source_text = 'kahvaltı'
        self.verify_service_audio_language(source_text, Service.Voicen, AudioLanguage.tr_TR, 'tr-TR')

    def test_azure_options(self):
        service = 'Azure'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {
            "name": "Microsoft Server Speech Text to Speech Voice (fr-FR, DeniseNeural)"
        }

        options = {'rate': 0.8, 'pitch': -10}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'fr-FR', cloudlanguagetools.options.AudioFormat.mp3)

    def test_azure_format_ogg(self):
        service = 'Azure'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {
            "name": "Microsoft Server Speech Text to Speech Voice (fr-FR, DeniseNeural)"
        }

        options = {'rate': 0.8, 'pitch': -10, 'format': 'ogg_opus'}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.assertTrue(audio_utils.is_ogg_opus_format(audio_temp_file.name))
        
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'fr-FR', audio_format=cloudlanguagetools.options.AudioFormat.ogg_opus)
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))        

    def verify_wav_voice(self, voice: cloudlanguagetools.ttsvoice.TtsVoice_v3, text: str, recognition_language: str, options=None):
        # assert that the wav format is in the list of supported formats
        self.assertTrue(cloudlanguagetools.options.AudioFormat.wav.name in 
                        voice.options[cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER]['values'])
        options = dict(options or {})
        options[cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER] = cloudlanguagetools.options.AudioFormat.wav.name
        audio_temp_file = self.manager.get_tts_audio(text, voice.service, voice.voice_key, options)
        audio_utils.assert_is_wav_format(self, audio_temp_file.name)

        self.recognize_and_verify_text(
            audio_temp_file, 
            text, 
            recognition_language, 
            cloudlanguagetools.options.AudioFormat.wav)

    def test_azure_format_wav(self):
        fr_voice = self.get_voice_by_lambda(Service.Azure, lambda x: x.name == 'Denise (Neural)')
        self.verify_wav_voice(fr_voice, self.FRENCH_INPUT_TEXT, 'fr-FR')

    def test_amazon_format_wav(self):
        fr_voice = self.get_voice_by_service_and_name(Service.Amazon, 'Mathieu')
        self.verify_wav_voice(fr_voice, self.FRENCH_INPUT_TEXT, 'fr-FR')

    def test_amazon_generative(self):
        amy_generative_voice = self.get_voice_by_lambda(Service.Amazon, 
            lambda x: x.voice_key['engine'] == 'generative' and 'Amy' in x.name)
        self.verify_voice_v3(amy_generative_voice, self.ENGLISH_INPUT_TEXT, 'en-GB')

    def test_elevenlabs_format_wav(self):
        fr_voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_multilingual_v2')
        self.verify_wav_voice(fr_voice, self.FRENCH_INPUT_TEXT, 'fr-FR')

    def test_elevenlabs_format_ogg_opus(self):
        voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_multilingual_v2')
        self.assertTrue(cloudlanguagetools.options.AudioFormat.ogg_opus.name in
                        voice.options[cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER]['values'])
        options = {cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: cloudlanguagetools.options.AudioFormat.ogg_opus.name}
        audio_temp_file = self.manager.get_tts_audio(self.FRENCH_INPUT_TEXT, voice.service, voice.voice_key, options)
        self.assertTrue(audio_utils.is_ogg_opus_format(audio_temp_file.name))
        self.recognize_and_verify_text(
            audio_temp_file, self.FRENCH_INPUT_TEXT, 'fr-FR',
            cloudlanguagetools.options.AudioFormat.ogg_opus)

    def test_elevenlabs_speed(self):
        voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_multilingual_v2')
        options = {'speed': 1.2}
        audio_temp_file = self.get_tts_audio_with_retry(self.FRENCH_INPUT_TEXT, voice.service, voice.voice_key, options)
        self.assertTrue(audio_utils.is_mp3_format(audio_temp_file.name))
        self.recognize_and_verify_text(
            audio_temp_file, self.FRENCH_INPUT_TEXT, 'fr-FR',
            cloudlanguagetools.options.AudioFormat.mp3)

    def test_elevenlabs_language_code(self):
        voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_v4')
        # ElevenLabs expects an ISO 639-1 code such as 'zh'
        options = {'language_code': 'zh'}
        audio_temp_file = self.get_tts_audio_with_retry(self.CHINESE_INPUT_TEXT, voice.service, voice.voice_key, options)
        self.assertTrue(audio_utils.is_mp3_format(audio_temp_file.name))

    def test_elevenlabs_unsupported_language_code(self):
        # a locale such as 'zh-CN' is rejected by ElevenLabs; this must be a permanent
        # InputError, not a retryable error (sentry ANKI-HYPER-TTS-HH7)
        voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_v4')
        options = {'language_code': 'zh-CN'}
        with self.assertRaises(cloudlanguagetools.errors.InputError) as ctx:
            self.manager.get_tts_audio(self.CHINESE_INPUT_TEXT, voice.service.name, voice.voice_key, options)
        self.assertIn("does not support language_code 'zh-CN'", str(ctx.exception))

    # mp3 bitrate tests
    # =================
    # Azure and ElevenLabs both natively support 192 kbps mp3, verify we get it.
    # Google and Gemini only emit a fixed 32 kbps mp3 natively on their newer voices, so
    # the mp3_hq format requests lossless LINEAR16 and re-encodes locally to 128 kbps.

    def verify_mp3_bitrate(self, voice: cloudlanguagetools.ttsvoice.TtsVoice_v3, text: str, min_bitrate_kbps: int,
            audio_format: cloudlanguagetools.options.AudioFormat = cloudlanguagetools.options.AudioFormat.mp3):
        self.assertIn(audio_format.name, voice.options[cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER]['values'])
        options = {cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: audio_format.name}
        audio_temp_file = self.get_tts_audio_with_retry(text, voice.service, voice.voice_key, options)
        self.assertTrue(audio_utils.is_mp3_format(audio_temp_file.name))
        bitrate_kbps = audio_utils.get_mp3_bitrate_kbps(audio_temp_file.name)
        self.assertGreaterEqual(bitrate_kbps, min_bitrate_kbps,
            f'{voice.service.name} mp3 bitrate {bitrate_kbps} kbps is below expected {min_bitrate_kbps} kbps')
        return audio_temp_file

    def test_azure_mp3_bitrate(self):
        voice = self.get_voice_by_lambda(Service.Azure, lambda x: x.name == 'Denise (Neural)')
        self.verify_mp3_bitrate(voice, self.FRENCH_INPUT_TEXT, 192)

    def test_elevenlabs_mp3_bitrate(self):
        voice = self.get_voice_by_lambda(Service.ElevenLabs,
            lambda x: 'Sarah' in x.name and x.voice_key['model_id'] == 'eleven_multilingual_v2')
        self.verify_mp3_bitrate(voice, self.FRENCH_INPUT_TEXT, 192)

    def test_google_mp3_hq_bitrate(self):
        voice = self.get_voice_by_lambda(Service.Google,
            lambda x: x.name == 'fr-FR-Chirp3-HD-Charon', assert_unique=True)
        audio_temp_file = self.verify_mp3_bitrate(voice, self.FRENCH_INPUT_TEXT, 128,
            audio_format=cloudlanguagetools.options.AudioFormat.mp3_hq)
        self.recognize_and_verify_text(
            audio_temp_file, self.FRENCH_INPUT_TEXT, 'fr-FR',
            cloudlanguagetools.options.AudioFormat.mp3_hq)

    def test_gemini_mp3_hq_bitrate(self):
        voice = self.get_voice_by_lambda(Service.Gemini,
            lambda x: 'Orus' in x.name, assert_unique=True)
        audio_temp_file = self.verify_mp3_bitrate(voice, self.ENGLISH_INPUT_TEXT, 128,
            audio_format=cloudlanguagetools.options.AudioFormat.mp3_hq)
        self.recognize_and_verify_text(
            audio_temp_file, self.ENGLISH_INPUT_TEXT, 'en-US',
            cloudlanguagetools.options.AudioFormat.mp3_hq)

    def test_google_format_wav(self):
        fr_voice = self.get_voice_by_lambda(Service.Google, 
            lambda x: AudioLanguage.fr_FR in x.audio_languages and 'Journey' not in x.name, assert_unique=False)
        self.verify_wav_voice(fr_voice, self.FRENCH_INPUT_TEXT, 'fr-FR')

    def test_naver_format_wav(self):
        ko_voice = self.get_voice_by_lambda(Service.Naver,
            lambda x: AudioLanguage.ko_KR in x.audio_languages, assert_unique=False)
        self.verify_wav_voice(ko_voice, self.KOREAN_INPUT_TEXT, 'ko-KR')

    def test_openai_format_wav(self):
        ko_voice = self.get_voice_by_lambda(Service.OpenAI,
            lambda x: AudioLanguage.en_US in x.audio_languages, assert_unique=False)
        self.verify_wav_voice(ko_voice, self.ENGLISH_INPUT_TEXT, 'en-US')

    def test_watson_format_wav(self):
        en_voice = self.get_voice_by_lambda(Service.Watson,
            lambda x: AudioLanguage.en_US in x.audio_languages, assert_unique=False)
        self.verify_wav_voice(en_voice, self.ENGLISH_INPUT_TEXT, 'en-US')

    def test_google_chirp3_english(self):
        chirp_en_voice = self.get_voice_by_lambda(Service.Google,
            lambda x: x.name == 'en-US-Chirp3-HD-Charon', assert_unique=True)
        self.verify_voice_v3(chirp_en_voice, self.ENGLISH_INPUT_TEXT, 'en-US')

    def test_google_chirp_hd_english(self):
        chirp_en_voice = self.get_voice_by_lambda(Service.Google,
            lambda x: x.name == 'en-US-Chirp-HD-O', assert_unique=True)
        self.verify_voice_v3(chirp_en_voice, self.ENGLISH_INPUT_TEXT, 'en-US')

    def test_google_chirp3_mandarin(self):
        chirp_zh_voice = self.get_voice_by_lambda(Service.Google,
            lambda x: x.name == 'cmn-CN-Chirp3-HD-Leda', assert_unique=True)
        self.verify_voice_v3(chirp_zh_voice, self.CHINESE_INPUT_TEXT_2, 'zh-CN')

    def test_google_chirp3_ssml(self):
        # https://github.com/Vocab-Apps/anki-hyper-tts/issues/357
        # SSML / pauses should work on Chirp3 HD voices, not be read literally
        chirp_en_voice = self.get_voice_by_lambda(Service.Google,
            lambda x: x.name == 'en-US-Chirp3-HD-Charon', assert_unique=True)
        source_text = 'hello <break time="50ms"/>world'
        self.verify_voice_v3(chirp_en_voice, source_text, 'en-US')

    @pytest.mark.skip(reason="journey voice seems to be gone")
    def test_google_voice_journey_old(self):
        service = 'Google'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {
            'name': 'en-US-Journey-F', 
            'language_code': 'en-US', 
            'ssml_gender': 'FEMALE'}

        # seems to return:
        # google.api_core.exceptions.InvalidArgument: 400 This voice currently only supports LINEAR16 and MULAW output.
        # ensure that exception is properly wrapped
        self.assertRaises(cloudlanguagetools.errors.RequestError, self.manager.get_tts_audio, source_text, service, voice_key, {})

    def test_google_format_ogg(self):
        service = 'Google'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {
            'language_code': 'fr-FR', 
            'name': 'fr-FR-Wavenet-E', 
            'ssml_gender': 'FEMALE'
        }

        options = {'format': 'ogg_opus'}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        file_type = magic.from_file(audio_temp_file.name)
        self.assertIn('Ogg data, Opus', file_type)
        
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'fr-FR', audio_format=cloudlanguagetools.options.AudioFormat.ogg_opus)
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))        

    def test_amazon_format_ogg(self):
        service = 'Amazon'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {'engine': 'neural', 'voice_id': 'Gabrielle'}

        options = {'format': 'ogg_vorbis'}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        file_type = magic.from_file(audio_temp_file.name)
        self.assertIn('Ogg data', file_type)
        
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'fr-FR', audio_format=cloudlanguagetools.options.AudioFormat.ogg_vorbis)
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))        

    def test_azure_ampersand(self):
        service = 'Azure'
        source_text = 'In my ignorance I had never heard country & western music.'

        voice_key = {
            "name": "Microsoft Server Speech Text to Speech Voice (en-US, AriaNeural)"
        }

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, {})
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'en-US')
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))        

    def test_fptai_options(self):
        service = 'FptAi'
        source_text = 'xin chào bạn của tôi'

        voice_key = {
            "voice_id": "fci_vietkhoa"
        }

        options = {'speed': 0.5}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'vi-VN')
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))

    def test_fptai_format_ogg_opus(self):
        # FPT returns Ogg Opus natively (response_format 'opus')
        # pytest tests/test_audio.py -k test_fptai_format_ogg_opus
        service = 'FptAi'
        source_text = 'xin chào bạn của tôi'
        voice_key = {'voice_id': 'fci_vietkhoa'}
        options = {cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: cloudlanguagetools.options.AudioFormat.ogg_opus.name}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)
        self.assertTrue(audio_utils.is_ogg_opus_format(audio_temp_file.name))
        audio_text = audio_utils.speech_to_text(self.manager, audio_temp_file, 'vi-VN',
            audio_format=cloudlanguagetools.options.AudioFormat.ogg_opus)
        self.assertEqual(audio_utils.sanitize_recognized_text(source_text), audio_utils.sanitize_recognized_text(audio_text))

    def test_fptai_speed_range(self):
        # the API must accept the speed range advertised in the voice options (it rejects > 2.0
        # even though the marketplace docs say 4.0)
        service = 'FptAi'
        voice_key = {'voice_id': 'fci_vietkhoa'}
        speed_option = self.manager.services[service].get_tts_voice_list()[0].get_options()['speed']
        for speed in [speed_option['min'], speed_option['max']]:
            audio_temp_file = self.manager.get_tts_audio('xin chào bạn của tôi', service, voice_key, {'speed': speed})
            audio = pydub.AudioSegment.from_mp3(audio_temp_file.name)
            self.assertGreater(len(audio), 0)

    def test_elevenlabs_english(self):
        source_text = 'This is the best restaurant in town.'
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.en_US, 'en-US')

    def test_elevenlabs_english_all_voices_charlotte(self):
        # pytest tests/test_audio.py -s --log-cli-level=INFO -k test_elevenlabs_english_all_voices_charlotte
        source_text = 'This is the best restaurant in town.'
        voice_list = self.get_voice_list_service_audio_language(Service.ElevenLabs, AudioLanguage.en_US)
        # pprint.pprint(voice_list)
        selected_voice_candidates = [x for x in voice_list if x['audio_language_code'] == 'en_US' and x['service'] == 'ElevenLabs']
        selected_voice_candidates = [x for x in selected_voice_candidates if 'Charlotte' in x['voice_name']]
        pprint.pprint(selected_voice_candidates)
        logger.info(f'number of voices: {len(selected_voice_candidates)}')
        # self.assertTrue(False)
        for voice in selected_voice_candidates:
            voice_str = f"{voice['voice_name']} {voice['voice_key']}"
            logger.info(f"testing voice {voice_str}")
            self.verify_voice(voice, source_text, 'en-US')
            logger.info(f'voice: {voice_str} passed')

    @skip_unreliable_clt_test()
    def test_elevenlabs_french(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.fr_FR, 'fr-FR')


    def test_elevenlabs_spanish(self):
        source_text = 'No me gusta la comida.'
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.es_ES, 'es-ES')

    def test_elevenlabs_italian(self):
        source_text = 'Non mi piace il cibo.'
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.it_IT, 'it-IT')

    def test_elevenlabs_german(self):
        source_text = 'Ich mag das Essen nicht.'
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.de_DE, 'de-DE')

    def test_elevenlabs_german(self):
        source_text = 'Ich mag das Essen nicht.'
        self.verify_service_audio_language(source_text, Service.ElevenLabs, AudioLanguage.de_DE, 'de-DE')        

    @skip_unreliable_clt_test()
    def test_elevenlabs_japanese(self):
        self.verify_service_japanese(Service.ElevenLabs)

    @skip_unreliable_clt_test()
    def test_elevenlabs_chinese(self):
        self.verify_service_chinese(Service.ElevenLabs)

    @skip_unreliable_clt_test()
    def test_elevenlabs_korean(self):
        self.verify_service_korean(Service.ElevenLabs)

    def test_elevenlabs_language_code_different_pronunciations(self):
        # Test that the same text can be pronounced differently based on language_code
        # This test requires Turbo v2.5 or Flash v2.5 models which support language_code
        
        # Find a voice with Turbo v2.5 model
        elevenlabs_voices = [x for x in self.voice_list if x['service'] == 'ElevenLabs']
        turbo_voices = [x for x in elevenlabs_voices if 'turbo_v2_5' in x['voice_key'].get('model_id', '')]
        
        if not turbo_voices:
            # Try Flash v2.5 if Turbo v2.5 not available
            turbo_voices = [x for x in elevenlabs_voices if 'flash_v2_5' in x['voice_key'].get('model_id', '')]
        
        if not turbo_voices:
            pytest.skip('No Turbo v2.5 or Flash v2.5 voices available for testing language_code')
        
        selected_voice = turbo_voices[0]
        voice_key = selected_voice['voice_key']
        
        # Test word that's pronounced differently in English vs French
        test_text = 'live'  # pronounced 'liv' in English, 'leev' in French context
        
        # Generate audio with English language code
        options_en = {'language_code': 'en'}
        audio_en = self.get_tts_audio_with_retry(test_text, 'ElevenLabs', voice_key, options_en)
        self.assertTrue(audio_utils.is_mp3_format(audio_en.name))
        
        # Generate audio with French language code
        options_fr = {'language_code': 'fr'}
        audio_fr = self.get_tts_audio_with_retry(test_text, 'ElevenLabs', voice_key, options_fr)
        self.assertTrue(audio_utils.is_mp3_format(audio_fr.name))
        
        # Both should generate valid audio files
        logger.info('Successfully generated audio with different language_code values')

    def test_elevenlabs_language_code_all_models(self):
        # ElevenLabs API now accepts language_code for all models
        elevenlabs_voices = [x for x in self.voice_list if x['service'] == 'ElevenLabs']
        if not elevenlabs_voices:
            pytest.skip('No ElevenLabs voices available')

        selected_voice = elevenlabs_voices[0]
        voice_key = selected_voice['voice_key']

        test_text = 'Hello world'
        options = {'language_code': 'en'}

        result = self.manager.get_tts_audio(test_text, 'ElevenLabs', voice_key, options)
        self.assertTrue(os.path.getsize(result.name) > 0)

    def test_openai_english(self):
        source_text = 'This is the best restaurant in town.'
        self.verify_service_audio_language_v3(source_text, Service.OpenAI, AudioLanguage.en_US, 'en-US')

    @pytest.mark.skip(reason="detection of openai french is unreliable")
    def test_openai_french(self):
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language(source_text, Service.OpenAI, AudioLanguage.fr_FR, 'fr-FR')

    def test_openai_ballad(self):
        # ballad seems to open support gpt-4o-mini-tts
        service = 'OpenAI'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {
            "name": "ballad"
        }
        options = {}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    def test_openai_model_options(self):
        # ballad should only have gpt-4o-mini-tts
        voice_ballad = self.get_voice_by_lambda(Service.OpenAI,
            lambda x: x.name == 'ballad', assert_unique=True)
        self.assertEqual(voice_ballad.options['model']['values'], ['gpt-4o-mini-tts'])

        voice_verse = self.get_voice_by_lambda(Service.OpenAI,
            lambda x: x.name == 'verse', assert_unique=True)
        self.assertEqual(voice_verse.options['model']['values'], ['gpt-4o-mini-tts'])        

        # alloy should have all options
        voice_alloy = self.get_voice_by_lambda(Service.OpenAI,
            lambda x: x.name == 'alloy', assert_unique=True)
        self.assertEqual(voice_alloy.options['model']['values'], ['gpt-4o-mini-tts',
            'tts-1-hd',
            'tts-1'])

    @pytest.mark.skip(reason="this is a test of unsupported cases")
    def test_openai_unsupported(self):
        service = 'OpenAI'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {
            # "name": "onyx"
            "name": "verse"
        }
        options = {'model': 'tts-1-hd'}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)


    def test_openai_english_gpt4o_mini(self):
        service = 'OpenAI'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {
            "name": "onyx"
        }
        options = {'model': 'gpt-4o-mini-tts'}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    def test_openai_english_gpt4o_instructions(self):
        service = 'OpenAI'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {
            "name": "onyx"
        }
        options = {
            'model': 'gpt-4o-mini-tts',
            'instructions': """
Accent/Affect: Warm, refined, and gently instructive, reminiscent of a friendly art instructor.

Tone: Calm, encouraging, and articulate, clearly describing each step with patience.

Pacing: Slow and deliberate, pausing often to allow the listener to follow instructions comfortably.

Emotion: Cheerful, supportive, and pleasantly enthusiastic; convey genuine enjoyment and appreciation of art.

Pronunciation: Clearly articulate artistic terminology (e.g., "brushstrokes," "landscape," "palette") with gentle emphasis.

Personality Affect: Friendly and approachable with a hint of sophistication; speak confidently and reassuringly, guiding users through each painting step patiently and warmly."""}

        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_english(self):
        """Test Gemini TTS with English"""
        source_text = self.ENGLISH_INPUT_TEXT
        self.verify_service_audio_language_v3(source_text, Service.Gemini, AudioLanguage.en_US, 'en-US')

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_french(self):
        """Test Gemini TTS with French"""
        source_text = self.FRENCH_INPUT_TEXT
        self.verify_service_audio_language_v3(source_text, Service.Gemini, AudioLanguage.fr_FR, 'fr-FR')

    @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_spanish(self):
        """Test Gemini TTS with Spanish"""
        source_text = self.SPANISH_INPUT_TEXT
        self.verify_service_audio_language_v3(source_text, Service.Gemini, AudioLanguage.es_ES, 'es-ES')

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_voice_options(self):
        """Test Gemini TTS with different voice and model options"""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        # Test with specific voice and pro model
        voice_key = {
            "name": "Kore"
        }
        options = {'model': 'gemini-2.5-pro-tts'}
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_different_voices(self):
        """Test Gemini TTS with different voice characteristics"""
        service = 'Gemini'
        source_text = 'This is a test of different Gemini voices.'

        voices_to_test = ['Zephyr', 'Puck', 'Charon', 'Kore']
        
        for voice_name in voices_to_test:
            voice_key = {"name": voice_name}
            options = {'model': 'gemini-2.5-flash-tts'}
            
            audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)
            
            # Verify file was created and has content
            self.assertIsNotNone(audio_temp_file)
            file_size = os.path.getsize(audio_temp_file.name)
            self.assertGreater(file_size, 1000, f'Audio file for voice {voice_name} should be at least 1KB')
            
            # Verify it's an audio file
            file_type = magic.from_file(audio_temp_file.name, mime=True)
            self.assertIn('audio', file_type, f'File for voice {voice_name} should be audio format')

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_ogg_format(self):
        """Test Gemini TTS with OGG format"""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT
        
        # Test with OGG format
        voice_key = {
            "name": "Zephyr"
        }
        options = {
            'model': 'gemini-2.5-flash-tts',
            'format': 'ogg_opus'
        }
        
        audio_temp_file = self.manager.get_tts_audio(source_text, service, voice_key, options)
        
        # Verify file was created and has content
        self.assertIsNotNone(audio_temp_file)
        file_size = os.path.getsize(audio_temp_file.name)
        self.assertGreater(file_size, 1000, 'OGG audio file should be at least 1KB')
        
        # Verify it's an OGG audio file
        file_type = magic.from_file(audio_temp_file.name, mime=True)
        self.assertIn('ogg', file_type, 'File should be OGG format')

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_language_code_french(self):
        """Test Gemini TTS honors the language_code option for French."""
        service = 'Gemini'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {"name": "Kore"}
        options = {'language_code': 'fr-FR'}

        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'fr-FR', cloudlanguagetools.options.AudioFormat.mp3)

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_prompt_option(self):
        """Test Gemini TTS forwards the prompt option to SynthesisInput."""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {"name": "Zephyr"}
        options = {
            'model': 'gemini-3.1-flash-tts-preview',
            'prompt': 'Speak in a calm, warm tone.',
        }

        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    # @skip_unreliable_clt_test() # rate limiting on gemini
    def test_gemini_model_flash_lite(self):
        """gemini-2.5-flash-lite-preview-tts was only served by Cloud Text-to-Speech, it is not
        available through the Gemini API and must be rejected without being retried."""
        with self.assertRaises(cloudlanguagetools.errors.InputError):
            self.manager.get_tts_audio(self.ENGLISH_INPUT_TEXT, 'Gemini', {"name": "Kore"},
                {'model': 'gemini-2.5-flash-lite-preview-tts'})

    # Gemini 3.8 models
    # ===============================================================

    def test_gemini_3_8_flash_english(self):
        """Gemini 3.8 Flash TTS, default options."""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {"name": "Kore"}
        options = {'model': 'gemini-3.8-flash-tts'}
        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    def test_gemini_3_8_flash_lite_english(self):
        """Gemini 3.8 Flash-Lite TTS."""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {"name": "Puck"}
        options = {'model': 'gemini-3.8-flash-lite-tts'}
        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    def test_gemini_3_8_french_autodetect(self):
        """Gemini 3.8 detects the input language without a language_code option."""
        service = 'Gemini'
        source_text = self.FRENCH_INPUT_TEXT

        voice_key = {"name": "Kore"}
        options = {'model': 'gemini-3.8-flash-tts'}
        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'fr-FR', cloudlanguagetools.options.AudioFormat.mp3)

    def test_gemini_3_8_style_prompt(self):
        """Gemini 3.8 forwards the prompt option as the speechMetadata style."""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {"name": "Zephyr"}
        options = {
            'model': 'gemini-3.8-flash-tts',
            'prompt': 'Speak in a calm, warm tone.',
        }
        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.mp3)

    def test_gemini_3_8_ogg_format(self):
        """Gemini 3.8 ogg_opus output is transcoded locally from the WAV response."""
        service = 'Gemini'
        source_text = self.ENGLISH_INPUT_TEXT

        voice_key = {"name": "Zephyr"}
        options = {
            'model': 'gemini-3.8-flash-tts',
            'format': 'ogg_opus'
        }
        audio_temp_file = self.get_tts_audio_with_retry(source_text, service, voice_key, options)

        self.assertTrue(audio_utils.is_ogg_opus_format(audio_temp_file.name))
        self.recognize_and_verify_text(
            audio_temp_file, source_text, 'en-US', cloudlanguagetools.options.AudioFormat.ogg_opus)

    def test_gemini_3_8_wav_format(self):
        """Gemini 3.8 wav output."""
        voice = self.get_voice_by_lambda(Service.Gemini, lambda x: 'Kore' in x.name, assert_unique=True)
        self.verify_wav_voice(voice, self.ENGLISH_INPUT_TEXT, 'en-US', options={'model': 'gemini-3.8-flash-tts'})

    def test_gemini_3_8_mp3_hq_bitrate(self):
        voice = self.get_voice_by_lambda(Service.Gemini,
            lambda x: 'Orus' in x.name, assert_unique=True)
        options = {
            'model': 'gemini-3.8-flash-tts',
            cloudlanguagetools.options.AUDIO_FORMAT_PARAMETER: cloudlanguagetools.options.AudioFormat.mp3_hq.name
        }
        audio_temp_file = self.get_tts_audio_with_retry(self.ENGLISH_INPUT_TEXT, voice.service, voice.voice_key, options)
        self.assertTrue(audio_utils.is_mp3_format(audio_temp_file.name))
        self.assertGreaterEqual(audio_utils.get_mp3_bitrate_kbps(audio_temp_file.name), 128)
        self.recognize_and_verify_text(
            audio_temp_file, self.ENGLISH_INPUT_TEXT, 'en-US',
            cloudlanguagetools.options.AudioFormat.mp3_hq)

    def test_azure_voice_list_v3_dragonhd_options(self):
        """Verify DragonHD voices have the DragonHD-specific parameters."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        dragonhd_voices = [x for x in azure_voices if 'DragonHD' in x.voice_key.get('name', '')]
        self.assertGreater(len(dragonhd_voices), 0, 'Should have at least one DragonHD voice')

        voice = dragonhd_voices[0]
        logger.info(f'DragonHD voice: {voice.name}, options: {pprint.pformat(voice.options)}')
        self.assertIn('temperature', voice.options)
        self.assertIn('top_p', voice.options)
        self.assertIn('top_k', voice.options)
        self.assertIn('cfg_scale', voice.options)
        # DragonHD should also have rate and pitch
        self.assertIn('rate', voice.options)
        self.assertIn('pitch', voice.options)

    def test_azure_voice_list_v3_style_options(self):
        """Verify voices with styles have style/styledegree parameters."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        style_voices = [x for x in azure_voices if 'style' in x.options]
        self.assertGreater(len(style_voices), 0, 'Should have at least one voice with styles')

        voice = style_voices[0]
        logger.info(f'Style voice: {voice.name}, style values: {voice.options["style"]["values"]}')
        self.assertIn('styledegree', voice.options)
        self.assertGreater(len(voice.options['style']['values']), 1)  # at least '' + one style

    def test_azure_voice_list_v3_role_options(self):
        """Verify voices with roles have role parameter."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        role_voices = [x for x in azure_voices if 'role' in x.options]
        self.assertGreater(len(role_voices), 0, 'Should have at least one voice with roles')

        voice = role_voices[0]
        logger.info(f'Role voice: {voice.name}, role values: {voice.options["role"]["values"]}')
        self.assertGreater(len(voice.options['role']['values']), 1)  # at least '' + one role

    def test_azure_voice_list_v3_plain_voice_no_extra_options(self):
        """Verify plain Neural voices don't have DragonHD/style/role parameters."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        plain_voices = [x for x in azure_voices
                        if 'DragonHD' not in x.voice_key.get('name', '')
                        and 'style' not in x.options
                        and 'role' not in x.options]
        self.assertGreater(len(plain_voices), 0)

        voice = plain_voices[0]
        self.assertNotIn('temperature', voice.options)
        self.assertNotIn('top_p', voice.options)
        self.assertNotIn('style', voice.options)
        self.assertNotIn('role', voice.options)
        self.assertIn('rate', voice.options)
        self.assertIn('pitch', voice.options)

    def test_azure_dragonhd_audio(self):
        """Generate audio with a DragonHD voice using custom parameters."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        dragonhd_voices = [x for x in azure_voices
                           if 'DragonHD' in x.voice_key.get('name', '')
                           and AudioLanguage.en_US in x.audio_languages]
        self.assertGreater(len(dragonhd_voices), 0, 'Should have at least one en-US DragonHD voice')

        voice = dragonhd_voices[0]
        logger.info(f'Testing DragonHD audio with voice: {voice.name}')
        options = {
            'temperature': 0.8,
            'top_p': 0.8,
            'top_k': 30,
            'cfg_scale': 1.5
        }
        audio_temp_file = self.get_tts_audio_with_retry(
            self.ENGLISH_INPUT_TEXT, voice.service.name, voice.voice_key, options)
        self.assertIsNotNone(audio_temp_file)
        file_size = os.path.getsize(audio_temp_file.name)
        self.assertGreater(file_size, 1000, 'DragonHD audio file should be at least 1KB')

    def test_azure_style_audio(self):
        """Generate audio with a voice using style parameter."""
        azure_voices = [x for x in self.voice_list_v3 if x.service == Service.Azure]
        style_voices = [x for x in azure_voices
                        if 'style' in x.options
                        and AudioLanguage.zh_CN in x.audio_languages]
        self.assertGreater(len(style_voices), 0, 'Should have at least one zh-CN voice with styles')

        voice = style_voices[0]
        # pick a non-empty style
        styles = [s for s in voice.options['style']['values'] if s]
        self.assertGreater(len(styles), 0)
        style = styles[0]
        logger.info(f'Testing style audio with voice: {voice.name}, style: {style}')
        options = {
            'style': style,
            'styledegree': 1.5
        }
        audio_temp_file = self.get_tts_audio_with_retry(
            self.CHINESE_INPUT_TEXT, voice.service.name, voice.voice_key, options)
        self.assertIsNotNone(audio_temp_file)
        file_size = os.path.getsize(audio_temp_file.name)
        self.assertGreater(file_size, 1000, 'Style audio file should be at least 1KB')
