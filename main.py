import logging
import os
import uuid
from datetime import datetime, timedelta
from urllib.parse import unquote

import uvicorn
import yt_dlp.version
from fastapi import BackgroundTasks, FastAPI, Response, Body

import config_manager
import download_manager
import process_utils
import programmation_persistence_manager
import ydl_api_ng_utils
from programmation_class import Programmation

try:
    os.mkdir('cookies')
    os.mkdir('logs')
except FileExistsError:
    pass

__cm = config_manager.ConfigManager()

__pu = {}
for queue in __cm.redis_queues:
    __pu[queue] = process_utils.ProcessUtils(__cm, queue_name=queue)

__pm = programmation_persistence_manager.ProgrammationPersistenceManager()

__cm.init_logger(file_name='api.log')

app = FastAPI()
enable_redis = False if __cm.get_app_params().get('_enable_redis') is not True else True


###
# Application
###

@app.get(__cm.get_app_params().get('_api_route_info'))
async def info_request(response: Response, token=None):
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    return {
        'ydl_engine': 'yt-dlp',
        'ydl_version': yt_dlp.version.__version__,
        'ydl_git_head': yt_dlp.version.RELEASE_GIT_HEAD,
        'ydl_api_ng_container_date': os.environ.get('DATE'),
        'ydl_api_ng_branch': os.environ.get('GIT_BRANCH'),
        'ydl_api_ng_revision': os.environ.get('GIT_REVISION'),
        'processed_config': {
            'meta_keys': __cm.get_keys_meta(),
            'app_config': __cm.sanitize_config_object(__cm.get_app_params_object()),
            'user_config': __cm.sanitize_config_object(__cm.get_all_users_params()),
            'preset_config': __cm.sanitize_config_object(__cm.get_all_preset_params()),
            'site_config': __cm.sanitize_config_object(__cm.get_all_sites_params()),
            'auth_config': __cm.sanitize_config_object(__cm.get_all_auth_params()),
            'location_config': __cm.sanitize_config_object(__cm.get_all_locations_params()),
            'template_config': __cm.sanitize_config_object(__cm.get_all_templates_params()),
            'workers_config': __cm.sanitize_config_object(__cm.get_all_workers_params()),
        }
    }


###
# Download
###

@app.get(__cm.get_app_params().get('_api_route_download'))
async def download_request(response: Response, background_tasks: BackgroundTasks, url, token=None, presets=None):
    param_url = unquote(url)
    param_token = unquote(token) if token is not None else None
    param_presets = unquote(presets).split(',') if presets is not None else None

    dm = download_manager.DownloadManager(__cm, param_url, param_presets, param_token)

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return {'status_code': response.status_code}

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    response.status_code = dm.get_api_status_code()

    if response.status_code != 400:
        if enable_redis:
            dm.process_downloads()
        else:
            background_tasks.add_task(dm.process_downloads)

    return dm.get_api_return_object()


@app.post(__cm.get_app_params().get('_api_route_download'))
async def download_request(response: Response, background_tasks: BackgroundTasks, url, body=Body(...), token=None):
    request_id = None
    param_url = unquote(url)
    param_token = unquote(token) if token is not None else None

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    if body.get('cookies') is not None:
        request_id = uuid.uuid4()
        cookies_files = open(f'cookies/{request_id}.txt', 'w')
        cookies_files.write(unquote(body.get('cookies')))
        cookies_files.close()

    programmation_object = body.get('programmation')
    generated_programmation = None
    programmation_end_date = None

    if programmation_object is not None:
        programmation_object['url'] = param_url
        programmation_object['user_token'] = token
        programmation_object['not_stored'] = True

        generated_programmation = Programmation(programmation=programmation_object, id=programmation_object.get('id'))

        if len(generated_programmation.errors) != 0:
            response.status_code = 400
            return generated_programmation.errors

        if generated_programmation.recording_duration is not None:
            generated_programmation.recording_stops_at_end = True
            programmation_end_date = datetime.now() + timedelta(minutes=generated_programmation.recording_duration)

    if generated_programmation is None:
        dm = download_manager.DownloadManager(__cm, param_url, None, param_token, body, request_id=request_id)
    else:
        dm = download_manager.DownloadManager(__cm, param_url, None, param_token, body,
                                              programmation_id=generated_programmation.id,
                                              programmation_end_date=programmation_end_date,
                                              programmation_date=datetime.now(),
                                              programmation=generated_programmation.get(),
                                              request_id=request_id)

    response.status_code = dm.get_api_status_code()

    if response.status_code != 400:
        if enable_redis:
            dm.process_downloads()
        else:
            background_tasks.add_task(dm.process_downloads)

    return dm.get_api_return_object()


@app.post(__cm.get_app_params().get('_api_route_download_batch'))
async def download_request(response: Response, background_tasks: BackgroundTasks, body=Body(...), token=None):
    request_id = None
    body_urls = body.get('urls') if body.get('urls') is not None and type(body.get('urls')) == list and len(
        body.get('urls')) != 0 else []

    param_token = unquote(token) if token is not None else None

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if body_urls == []:
        response.status_code = 400
        return {'status_code': response.status_code, 'status_message': "No url provided"}

    if body.get('cookies') is not None:
        request_id = uuid.uuid4()
        cookies_files = open(f'cookies/{request_id}.txt', 'w')
        cookies_files.write(unquote(body.get('cookies')))
        cookies_files.close()

    return_object = []
    for url in body_urls:
        dm = download_manager.DownloadManager(__cm, url, None,
                                              param_token,
                                              body,
                                              request_id=request_id,
                                              relaunch_failed_mode=True)
        if enable_redis:
            dm.process_downloads()
        else:
            background_tasks.add_task(dm.process_downloads)

        return_object.append(dm.get_api_return_object())
    return return_object


@app.get(f"{__cm.get_app_params().get('_api_route_download')}/{'{redis_id}'}/failed")
async def relaunch_failed_download(response: Response, redis_id, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    for __sub_pu in __pu:
        response.status_code, return_object = __pu.get(__sub_pu).relaunch_failed(redis_id, user_token=token)

        if response.status_code != 404:
            return return_object

    return return_object


@app.get(f"{__cm.get_app_params().get('_api_route_download')}/{'{redis_id}'}")
async def relaunch_download(response: Response, redis_id, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    for __sub_pu in __pu:
        response.status_code, return_object = __pu.get(__sub_pu).relaunch_job(redis_id, user_token=token)

        if response.status_code != 404:
            return return_object

    return return_object


###
# Video
###

@app.get(__cm.get_app_params().get('_api_route_extract_info'))
async def extract_info_request(response: Response, url, token=None):
    param_url = unquote(url)
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    info, is_error = download_manager.DownloadManager.extract_info(param_url)

    if is_error:
        response.status_code = 400

    return info


@app.post(__cm.get_app_params().get('_api_route_extract_info'))
async def download_request(response: Response, background_tasks: BackgroundTasks, url, body=Body(...), token=None):
    request_id = None

    param_url = unquote(url)
    param_token = unquote(token) if token is not None else None

    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    if body.get('cookies') is not None:
        request_id = uuid.uuid4()
        cookies_files = open(f'cookies/{request_id}.txt', 'w')
        cookies_files.write(unquote(body.get('cookies')))
        cookies_files.close()

    info, is_error = download_manager.DownloadManager.extract_info(
        param_url,
        request_id=request_id,
        extract_flat=body.get('extract_flat')
    )

    if is_error:
        response.status_code = 400

    return info


###
# Process
###
@app.get(__cm.get_app_params().get('_api_route_active_downloads'))
async def active_downloads_request(response: Response, token=None, redis_queue=None):
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return __pu.get(redis_queue).get_active_downloads_list(user_token=token)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        queue_content = {}
        for __sub_pu in __pu:
            queue_content = ydl_api_ng_utils.merge_redis_registries(queue_content,
                                                                    __pu.get(__sub_pu).get_active_downloads_list(
                                                                        user_token=token))

        return queue_content


@app.get(f"{__cm.get_app_params().get('_api_route_active_downloads')}/id/{'{pid}'}")
async def find_download_by_id(response: Response, background_tasks: BackgroundTasks, pid, token=None,
                              redis_queue=None):
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    found_job = None

    for __sub_pu in __pu:
        found_job = __pu.get(__sub_pu).find_job_by_id(unquote(pid), user_token=token)

        if found_job is not None:
            return __pu.get(__sub_pu).sanitize_job(found_job)

    if found_job is None:
        response.status_code = 404
        return

    return found_job


@app.get(f"{__cm.get_app_params().get('_api_route_active_downloads')}/terminate/{'{pid}'}")
async def terminate_active_download_request(response: Response, background_tasks: BackgroundTasks, pid, token=None,
                                            redis_queue=None):
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return_status = __pu.get(redis_queue).terminate_active_download(unquote(pid), background_tasks=background_tasks, user_token=token)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        for __sub_pu in __pu:
            return_status = __pu.get(__sub_pu).terminate_active_download(unquote(pid),
                                                                         background_tasks=background_tasks, user_token=token)

            if return_status is not None:
                return return_status

    if return_status is None:
        response.status_code = 404
        return

    return return_status


@app.get(f"{__cm.get_app_params().get('_api_route_active_downloads')}/terminate")
async def terminate_all_active_downloads_request(response: Response, background_tasks: BackgroundTasks, token=None,
                                                 redis_queue=None):
    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return __pu.get(redis_queue).terminate_all_active_downloads(background_tasks=background_tasks, user_token=token)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        terminated_jobs = []
        for __sub_pu in __pu:
            terminated_jobs = terminated_jobs + __pu.get(__sub_pu).terminate_all_active_downloads(
                background_tasks=background_tasks, user_token=token)

        return terminated_jobs


@app.get(f"{__cm.get_app_params().get('_api_route_queue')}")
async def active_downloads_request(response: Response, token=None, redis_queue=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return __pu.get(redis_queue).get_queue_content('all', user_token=token)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        queue_content = {}
        for __sub_pu in __pu:
            queue_content = ydl_api_ng_utils.merge_redis_registries(queue_content,
                                                                    __pu.get(__sub_pu).get_queue_content('all',
                                                                                                         user_token=token))

        return queue_content


@app.delete(f"{__cm.get_app_params().get('_api_route_queue')}")
async def clear_registries(response: Response, token=None, redis_queue=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return __pu.get(redis_queue).clear_all_but_pending_and_started(user_token=token)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        for __sub_pu in __pu:
            __pu.get(__sub_pu).clear_all_but_pending_and_started(user_token=token)

        return None


@app.put(f"{__cm.get_app_params().get('_api_route_queue')}/{'{pid}'}")
async def update_active_download_download_metadata(response: Response, pid, body=Body(...), token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    for entry in ['downloaded_files', 'error_files', 'files', 'filename_info']:
        try:
            del body[entry]
            logging.getLogger("api").warning(f'Entry {entry} removed from metadata')
        except KeyError:
            pass

    if user is False:
        response.status_code = 401
        return

    if body.get('programmation_end_date') is not None:
        try:
            datetime.fromisoformat(body.get('programmation_end_date'))
        except Exception as error:
            response.status_code = 400
            return str(error)

    for __sub_pu in __pu:
        updated_job = __pu.get(__sub_pu).update_active_download_metadata(id=unquote(pid), metadata=body, **kwargs)

        if updated_job is not None:
            return updated_job

    response.status_code = 404
    return


@app.get(f"{__cm.get_app_params().get('_api_route_queue')}/{'{registry}'}")
async def active_downloads_request(response: Response, registry, token=None, redis_queue=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False:
        response.status_code = 401
        return

    if redis_queue is not None and __pu.get(redis_queue) is not None:
        return __pu.get(redis_queue).get_queue_content(registry)
    elif redis_queue is not None and __pu.get(redis_queue) is None:
        response.status_code = 404
        return f'Redis queue {redis_queue} does not exist'
    else:
        queue_content = {}
        for __sub_pu in __pu:
            queue_content = ydl_api_ng_utils.merge_redis_registries(queue_content,
                                                                    __pu.get(__sub_pu).get_queue_content(registry, user_token=token))
    return queue_content


###
# Programmation
###

@app.get(f"{__cm.get_app_params().get('_api_route_programmation')}")
async def get_all_active_programmations(response: Response, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    programmations = __pm.get_all_programmations(user_token=token)

    for programmation in programmations:
        programmation['user_token'] = None

    return programmations


@app.post(f"{__cm.get_app_params().get('_api_route_programmation')}")
async def add_programmation(response: Response, background_tasks: BackgroundTasks, url, override=None, body=Body(...),
                            token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)
    param_url = unquote(url)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    programmation_object = body
    programmation_object['url'] = param_url
    programmation_object['user_token'] = token

    prog = Programmation(programmation=programmation_object, id=programmation_object.get('id'))

    added = __pm.add_programmation(programmation=prog, override=override == 'true')

    if len(prog.errors) != 0:
        response.status_code = 400
        return prog.errors
    else:
        return added.get()


@app.delete(f"{__cm.get_app_params().get('_api_route_programmation')}/{'{id}'}")
async def delete_programmation_by_id(response: Response, id, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    existing_programmation = __pm.get_programmation_by_id(id)
    if user is not None and user is not False and existing_programmation.user_token != user.get('_token'):
        response.status_code = 403
        return

    deleted_programmation = __pm.delete_programmation_by_id(id=id)

    if deleted_programmation is not None:
        deleted_programmation['user_token'] = ''
    else:
        response.status_code = 404
        return

    return deleted_programmation


@app.delete(f"{__cm.get_app_params().get('_api_route_programmation')}")
async def delete_programmation_by_url(response: Response, url, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)
    param_url = unquote(url)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    if param_url == '':
        response.status_code = 400
        return {'status_code': response.status_code}

    deleted_programmations = __pm.delete_programmation_by_url(url=url, user_token=token)

    if deleted_programmations is not None:
        for programmation in deleted_programmations:
            programmation['user_token'] = ''
    else:
        return []

    return deleted_programmations


@app.put(f"{__cm.get_app_params().get('_api_route_programmation')}/{'{id}'}")
async def update_programmation_by_id(response: Response, id, body=Body(...), token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    existing_programmation = __pm.get_programmation_by_id(id)
    if user is not None and user is not False and existing_programmation.user_token != user.get('_token'):
        response.status_code = 403
        return

    body["user_token"] = token
    updated_programmation = __pm.update_programmation_by_id(id=id, programmation=body)

    if updated_programmation is None:
        response.status_code = 404
        return

    if len(updated_programmation.errors) != 0:
        response.status_code = 400
        return updated_programmation.errors

    return updated_programmation.get()


@app.get(f"{__cm.get_app_params().get('_api_route_programmation')}/{'{id}'}/trigger")
async def trigger_programmation(response: Response, id, token=None):
    if not enable_redis:
        response.status_code = 409
        return "Redis management is disabled"

    param_token = unquote(token) if token is not None else None
    user = __cm.is_user_permitted_by_token(param_token)

    if user is False \
            or (user is not None and user.get('_allow_programmation') is None) \
            or (user is not None and user.get('_allow_programmation') is not None and user.get(
        '_allow_programmation') is False):
        response.status_code = 401
        return

    programmation = __pm.get_programmation_by_id(id)

    if user is not None and user is not False and programmation.user_token != user.get('_token'):
        response.status_code = 403
        return

    if programmation is None:
        response.status_code = 404

    effective_duration = programmation.recording_duration

    if effective_duration is not None and programmation.recording_stops_at_end:
        programmation_end_date = datetime.now().replace(second=0, microsecond=0) + timedelta(
            minutes=effective_duration)
    else:
        programmation_end_date = None

    dm = download_manager.DownloadManager(__cm,
                                          programmation.url,
                                          programmation.presets,
                                          programmation.user_token,
                                          programmation_id=programmation.id,
                                          programmation_end_date=programmation_end_date,
                                          programmation_date=datetime.now(),
                                          programmation=programmation.get()
                                          )
    if dm.get_api_status_code() != 400:
        dm.process_downloads()

    return dm.get_api_return_object()


if __name__ == '__main__':
    uvicorn.run(app, host=__cm.get_app_params().get('_listen_ip'), port=__cm.get_app_params().get('_listen_port'),
                log_config=None)
