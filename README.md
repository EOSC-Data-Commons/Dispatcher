# Dispatcher

Dispatcher implements the entrypoint of **EOSC Data Player** in the architecture of [EOSC Data Commons](https://eosc-data-commons.eu). 
As such, it consumes an ROCrate object (either ZIP file or just its `ro-crate-metadata.json`) containing references to workflow and its input files, 
and instantiates an environment for the user, where the data are available and the workflow can be started.

The implementation of ROCrate parsing together with minimalistic specification of the covered functionality and working examples was moved to a standalone repository [EOSC-Data-Commons/vre_rocrate](https://github.com/EOSC-Data-Commons/vre_rocrate).

The endpoint accepts requests at the paths:
- `/requests/zip_rocrate`: POST, ROCrate as a zip file in the body
- `/requests/metadata_rocrate`: POST, only the `ro-crate-metatada.json` in the body
- `/requests/{task_id}`: GET, task status; DELETE, cancel the flow and/or tear down delivered infrastructure (owner-enforced)
- `/requests/`: GET, list the caller's tasks
- `/anon_requests/...`: same POST/GET/DELETE for anonymous access (owner-less records keyed by bearer task_id)
- `/vres`: GET, lists the VRE types accepted as `programmingLanguage` of the crate (placeholder implementations are left out)

Every POST returns `202 {task_id}` immediately; the flow executes in the
background and the client polls `GET /requests/{task_id}` for
`{task_id, status, stage?, result?, error?}` (`PENDING → PROGRESS →
SUCCESS | FAILURE | DESTROYED`; on success the result carries the URL of
the prepared environment). An invalid RO-Crate is rejected synchronously
with `400`, an unknown task_id yields `404`, and reading or deleting
another user's task yields `403`. `DESTROYED` marks delivered
infrastructure the user tore down via DELETE.

## Architecture (async execution)

Since the async-execution rewrite (see
[`plans/async-execution-architecture-v3.md`](plans/async-execution-architecture-v3.md)),
the dispatcher is a **single async runtime**: every flow runs as an
`asyncio` task inside the uvicorn process that received the POST, with all
outbound HTTP going through a shared `httpx` client with per-call tenacity
retries (transient errors only) and bounded poll loops. There is **no
Celery worker tier and no Redis** anymore.

Task status, owner identity, and the IM infrastructure registry persist in
a single **SQLite file** (WAL mode, `synchronous=FULL`, `aiosqlite` access,
`PRAGMA user_version` migrations; setting `db_path`). A recovery manager
(janitor) runs at startup and every `janitor_interval` seconds: IM-in-flight
flows are resumed from their persisted `im_inf_id` (the IM server keeps
provisioning), stale heartbeats are marked `FAILED("worker lost")`, and
undestroyed infrastructure of failed flows is reaped.

Deploy with **one uvicorn worker** (no `--workers N`): live flows live in
the receiving worker's memory, so the "does anyone own this flow?" liveness
check must stay unambiguous; flows are I/O-bound and one core suffices.

### VRE provider healthcheck

Before a request is dispatched, the target VRE provider URL (the default service, or `runtimePlatform` from the crate) is probed with a short-timeout HTTP GET. If the provider is unreachable, returns an HTTP 5xx, or does not respond in time, the request task fails immediately with `VREUnavailableError` instead of hanging on provider timeouts. Services that are about to be deployed via Infrastructure Manager are not probed (they do not exist yet).

Configured via environment variables (see `app/config.py`):
- `VRE_HEALTHCHECK_ENABLED` (default `true`) — set to `false` to disable probing
- `VRE_HEALTHCHECK_TIMEOUT` (default `3.0`) — probe timeout in seconds

### EGI membership check for IM deployments

For authenticated requests that create an IM-backed runtime platform
(`runtimePlatform.installUrl`), the dispatcher calls EGI Check-in userinfo with
the caller's access token and requires this exact entitlement:

`urn:mace:egi.eu:group:vo.access.egi.eu:role=vm_operator#aai.egi.eu`

A missing entitlement rejects the POST with `403` before a task or infrastructure
is created. If Check-in cannot verify membership, the request fails closed with
`503`. Flows using an existing provider URL are not gated, and membership is never
rechecked on GET or DELETE, so users can still inspect and tear down existing
infrastructure after their membership changes.

Configured via environment variables (see `app/config.py`):
- `AAI_MEMBERSHIP_CHECK_ENABLED` (default `true`)
- `AAI_REQUIRED_GROUP` (default `vo.eosc-data-commons.eu`)
- `AAI_REQUIRED_ROLE` (default `vm_operator`)
- `AAI_USERINFO_TIMEOUT` (default `5.0`) — seconds for the single-shot userinfo probe

## Deployment

Production installation of Dispatcher, operated by CESNET, runs at https://player.eosc-data-commons.eu/. Authentication via EGI CheckIn (production environment) is required.
This installation is deplyed with CI/CD on tagging **vX.Y.Z** in this repository.

Development installation is deployed at https://dev1.player.eosc-data-commons.eu/ (authenticated in EGI CheckIn demo environment).
This installation is deployed from the head of master branch in this repository, i.e. after successfull merge of any PR.

## Testing quickstart

We do our best to keep [development instance](https://dev1.player.eosc-data-commons.eu/docs) running the current version, and it is available for testing.
Report if anything is broken via Gighub issues, please.

1. Go to https://dev1.player.eosc-data-commons.eu; this should redirect you to EGI CheckIn identity provider
2. You will be redirected to /docs; this is an automatically generated Swagger UI page capable of making test calls
3. Choose an example in https://github.com/EOSC-Data-Commons/vre_rocrate/tree/master/tests/fixtures (refer to brief description below):
   - grab `ro-crate-metadata.json` if it is the only file of the example
   - make a flat zip file containing all the files of the example otherwise
4. POST the file via the Swagger to `/requests/metadata_rocrate` or `/requests/zip_rocrate`. The server returns `request_id`
5. GET `/requests/YOUR_REQUEST_ID` repeatedly to monitor processing of the request
6. If everythings goes right, `SUCCESS` status is returned finally, containing the endpoint to the target VRE
7. If anything goes wrong, check you are still authenticated by calling GET /oauth2/token. If you don't see the token, follow step 1.

## Contribution
1. You'll need VS Code.
2. To avoid inconsistend formatting we provide a VS Code settings for you to follow the standard formatting executed automatically. 
3. Head over to Extension tab inside your VS Code and install [Black formatter extension](https://marketplace.visualstudio.com/items?itemName=ms-python.black-formatter)
4. To install python venv use `python3 -m venv venv` and `source venv/bin/activate` to activate it.
5. Install requirements by `pip install -r requirements.txt`
6. Set VS Code to use this virtual environment by using `CTRL-SHIFT-P` and `Python: Select Interpreter` and then your virtual environment (Should be Python 3.x.x (venv) ./venv/bin/python)
7. The formatting happens automatically when saving a file.
   
## Independent deployment

To deploy your own Dispatcher instance you need:

1. Prepare a clean Ubuntu machine (VM) with public ip, DNS name `DISPATCHER_HOSTNAME` and at least ports 22, 80, and 443 open, and make sure (install public key etc) `ssh ubuntu@DISPATCHER_HOSTNAME` works from your current environment.
2. Register `DISPATCHER_HOSTNAME` as a service provider with EGI Checkin (development instance):
   - Go to https://aai.egi.eu/federation/egi/services/ and log in
   - Click on `New service`, choose `Demo` for `Integration Environment`, and fill in the few mandatory fields
       - alternatively, use `Development` and change `api.environment` in `ansible/group_vars/dispatchers/vars.yml` to `dev`; in the Development environment, one can approve the service registration him/herself getting faster turnaround, but it may not be stable
   - Click on `Protocol specific` and choose `OIDC Service`; keep the defautl values except the following
   - Provide two `Redirect URI` values:
       - `https://DISPATCHER_HOSTNAME/oauth2/egi-checkin/token`
       - `https://DISPATCHER_HOSTNAME/docs/oauth2-redirect`
   - Keep `PKCE will not be used` despite of the warning
   - Enable refresh tokens
   - Submit the form and self-approve it (one can do so in the development environment)
5. Create Ansible vault in `ansible/host_vars/DISPATCHER_HOSTNAME/secrets.yml` (protected with a password stored in `ansible/.vault-password.txt`) and fill it with values grabbed from the service registration form:
```
oauth2:
  client_id: "YOUR-CLIENT-ID"
  client_secret: "YOUR-CLIENT-SECRET"
```
8. Add DISPATCHER_HOSTNAME server's domain defined in `ansible/hosts.yml` among `dispatcher.hosts`
9. `cd ansible`
10. `ansible-playbook dispatcher.yml`

### Deployments without EGI Secret Store access

VIP API keys are normally resolved per-user from the EGI Secret Store (vault). On dev instances
whose users cannot authenticate against that vault, a static key can be configured instead —
it then overrides the vault lookup entirely (pass your personal VIP key):

- Ansible deploy: `ansible-playbook dispatcher.yml -l DISPATCHER_HOSTNAME --extra-vars "vip_api_key=YOUR_KEY"`
- Local run: `export VIP_API_KEY=YOUR_KEY`

Note the playbook must be re-run with the extra variable every time — redeploying without it
reverts to vault lookup. Never commit the key value anywhere in the repository.


## Example API Calls

Go to https://DISPATCHER_HOSTNAME/oauth2/login, which will redirect you to EGI CheckIn for the login sequence.
Then it lands back to https://DISPATCHER_HOSTNAME/docs, where API calls are available

### Galaxy

Going to https://usegalaxy.eu/,
Dispatcher creates a landing page with simple workflow, that accepts a `txt` file and creates its reversed copy.

1. `POST /requests/metadata_rocrate`. Use the Galaxy fixture from [vre-rocrate](https://github.com/EOSC-Data-Commons/vre_rocrate) (`tests/fixtures/galaxy/ro-crate-metadata.json`) as payload.
2. `GET /requests/REQUEST-UUID` to retrieve the target URL to execute the workflow. The UUID is returned by the POST request above

### Galaxy TOSCA
Similar to Galaxy but it goes via [Infrastructure Manager](https://www.grycap.upv.es/im/index.php) to set up a private Galaxy instance.
Highly experimental so far.

### Scipion TOSCA
Deploy [Scipion](https://scipion.i2pc.es/) cryo EM data processing package via  [Infrastructure Manager](https://www.grycap.upv.es/im/index.php).
Probably not fully working yet.

### Simple Binder

Trivial Jupyter notebook (print the Pi value). 
The test talks to [EGI Notebooks](https://replay.notebooks.egi.eu/) by default.
Change `#destination` in `ro-crate-metadata.json` eventually.

Zip the content of the simple-binder fixture from [vre-rocrate](https://github.com/EOSC-Data-Commons/vre_rocrate) (`tests/fixtures/simple-binder/`) and post the file to `/requests/zip_rocrate/`

### More realistict Binder

Testing notebook stolen from our other project, which takls to our service to find similar AlphaFold protein structures and displays their alignment.

Again, zip the alphafind-notebook fixture from [vre-rocrate](https://github.com/EOSC-Data-Commons/vre_rocrate) (`tests/fixtures/alphafind-notebook/`) and post the file to `/requests/zip_rocrate/`

### ScienceMesh
Dispatches an RO-Crate as an embedded OCM (Open Cloud Mesh) share to a ScienceMesh node (default: CERNBox). The `sender` and `owner` of the share are resolved from the authenticated user's EGI Check-in identity, while the `receiver` is read from the crate's `"Shared With"` input parameter. For local testing, run the `test/sciencemesh/sciencemesh_vre_stub.py` server stub and POST `test/sciencemesh/ro-crate-metadata.json`.

1. `POST /requests/metadata_rocrate`. Use the ScienceMesh fixture from [vre-rocrate](https://github.com/EOSC-Data-Commons/vre_rocrate) (`tests/fixtures/sciencemesh/ro-crate-metadata.json`) as payload. Only the `"Shared With"` input parameter's receiver needs to be modified in the RO-Crate
2. `GET /requests/REQUEST-UUID` to retrieve the target URL to access ScienceMesh. The UUID is returned by the POST request above

---

![Funded by EU](EU_blue.png) 

_EOSC Data Commons is funded by the European Union Grant Agreement Number 101188179_
