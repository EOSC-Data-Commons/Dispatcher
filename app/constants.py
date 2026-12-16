GALAXY_DEFAULT_SERVICE = "https://usegalaxy.eu/"
GALAXY_WORKFLOW_TARGET_TYPE = "trs_url"
GALAXY_PUBLIC_DEFAULT = False
WORKFLOWHUB_TRS_API = "https://workflowhub.eu/ga4gh/trs/v2"

BINDER_DEFAULT_SERVICE = "https://mybinder.org"

SCIENCEMESH_DEFAULT_DOMAIN = "eosc.cernbox.cern.ch"

SCIPION_DEFAULT_SERVICE = "https://scipion.i2pc.es/"

OSCAR_DEFAULT_SERVICE = "https://oscar.vre.eosc-data-commons.eu"
OSCAR_RUN_TIMEOUT = 300
OSCAR_DEFAULT_TIMEOUT = 60

VIP_DEFAULT_SERVICE = "https://vip.creatis.insa-lyon.fr"
VIP_DEFAULT_RESULTS_LOCATION = "/vip/Home"

IM_SEQUENCE_STARTED = "IM sequence started"
IM_SEQUENCE_FINISHED = "IM sequence finished"
IM_SEQUENCE_SUCCESSFUL = "IM sequence successful"

JUPYTER_DEFAULT_SERVICE = "https://notebooks-dev.egi.zcu.cz"

MDDASH_DEFAULT_SERVICE = "https://mddash-edc.dyn.cloud.e-infra.cz"
MDDASH_DEFAULT_PROTOCOL = "https://github.com/sb-ncbr/mddash-notebooks.git"
# MDDash experiment input: scalar PDB accession carried by a workflow input parameter
MDDASH_PDB_INPUT_PARAM = "pdb_id"

# ScienceMesh share parties travel as workflow input parameters
SCM_SHARE_WITH_INPUT_PARAM = "Shared With"

# OCM HTTP Message Signatures (RFC 9421). The OCM spec requires this tag on the signature.
OCM_SIGNATURE_TAG = "ocm"

# RRP (Reproducible Research Platform, https://rrp-eosc.ethz.ch/)
RRP_DEFAULT_SERVICE = "https://rrp-eosc.ethz.ch"
RRP_CREATE_PROJECT_PATH = "/external/dispatcher/v1/projects"
RRP_DEFAULT_RESOURCES = {"cpu": 1.0, "memMb": 2048}
RRP_DEFAULT_BRANCH = "main"
RRP_DOI_URL_PREFIX = "https://doi.org/"
RRP_ROOT_PATH_PREFIX = "__ROOT__/"
