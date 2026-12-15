import os
import sys
import logging
import pprint
import shutil

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import cloudlanguagetools.servicemanager
import cloudlanguagetools.encryption
import cloudlanguagetools.constants

# temporary debugging helpers, run with: uv run python utils/debug.py <function name>


def get_manager():
    manager = cloudlanguagetools.servicemanager.ServiceManager(cloudlanguagetools.encryption.load_configuration())
    return manager


def gemini_3_8_sample(text='This is the best restaurant in town.', voice_name='Kore',
        model='gemini-3.8-flash-tts', audio_format='mp3', prompt='', output_filename='gemini_3_8_sample'):
    """Synthesize one sample with a Gemini 3.8 model and copy it next to the current directory."""
    manager = get_manager()
    options = {'model': model, 'format': audio_format}
    if prompt:
        options['prompt'] = prompt
    audio_temp_file = manager.get_tts_audio(text, cloudlanguagetools.constants.Service.Gemini.name, {'name': voice_name}, options)
    extension = {'ogg_opus': 'ogg', 'mp3_hq': 'mp3'}.get(audio_format, audio_format)
    output_path = f'{output_filename}.{extension}'
    shutil.copy(audio_temp_file.name, output_path)
    print(f'wrote {output_path}')


def elevenlabs_models():
    """Dump the raw ElevenLabs /v1/models response (model_id, name, tts capability)."""
    import requests
    manager = get_manager()
    service = manager.services[cloudlanguagetools.constants.Service.ElevenLabs.name]
    response = requests.get('https://api.elevenlabs.io/v1/models', headers=service.get_headers(), timeout=30)
    response.raise_for_status()
    for model in response.json():
        print(model['model_id'], '|', model['name'], '| tts:', model['can_do_text_to_speech'], '| languages:', len(model.get('languages', [])))
        pprint.pprint({k: v for k, v in model.items() if k != 'languages'})
        print()


def elevenlabs_unmapped_languages():
    """For each ElevenLabs TTS model, print the language ids that get_audio_language cannot map."""
    import requests
    manager = get_manager()
    service = manager.services[cloudlanguagetools.constants.Service.ElevenLabs.name]
    response = requests.get('https://api.elevenlabs.io/v1/models', headers=service.get_headers(), timeout=30)
    response.raise_for_status()
    for model in response.json():
        if not model['can_do_text_to_speech']:
            continue
        failed = []
        for language_record in model['languages']:
            language_id = language_record['language_id']
            try:
                service.get_audio_language(language_id)
            except Exception as e:
                failed.append(f"{language_id} ({language_record.get('name')}): {type(e).__name__} {e}")
        print(f"{model['model_id']}: {len(model['languages'])} languages, {len(failed)} unmapped")
        for f in failed:
            print('   ', f)


def fptai_voices():
    """Print the FPT.TTS-pro voice list published by the FPT marketplace (public API, no key)."""
    import cloudlanguagetools.fptai
    for option in cloudlanguagetools.fptai.get_marketplace_voice_options():
        print(option['value'], '|', option['label'])


def fptai_response_formats(formats='mp3,wav,opus,ogg,ogg_opus,aac,flac,pcm'):
    """Probe which response_format values the FPT.TTS-pro endpoint accepts, print status, content-type and magic bytes."""
    import requests
    import cloudlanguagetools.fptai
    manager = get_manager()
    service = manager.services[cloudlanguagetools.constants.Service.FptAi.name]
    headers = {'Authorization': f'Bearer {service.api_key}', 'Content-Type': 'application/json'}
    for response_format in formats.split(','):
        data = {'model': cloudlanguagetools.fptai.FPTAI_TTS_MODEL, 'input': 'xin chào', 'voice': 'fci_vietkhoa',
            'response_format': response_format}
        response = requests.post(cloudlanguagetools.fptai.FPTAI_TTS_URL, headers=headers, json=data, timeout=60)
        body = response.content[:200] if response.status_code != 200 else response.content[:16]
        print(response_format, '|', response.status_code, '|', response.headers.get('content-type'), '|', len(response.content), '|', body)


if __name__ == '__main__':
    logging.basicConfig(level=logging.DEBUG, format='%(asctime)s %(name)s %(levelname)s %(message)s')
    function_name = sys.argv[1]
    globals()[function_name](*sys.argv[2:])
