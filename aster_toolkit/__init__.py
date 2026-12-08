"""
ASTER Tools Package

All tools for the Agentic Science Toolkit for Exoplanet Research.
"""
from .taurex.forward_model import RunTaurexTransmissionModelTool, RunTaurexEmissionModelTool
from .taurex.set_paths import SetTaurexPaths
from .taurex.retrieval import SimulateTaurexRetrieval
from .taurex.parfile_tools import WriteTaurexParameterFile
from .data_acquisition.exoarchive import GetExoplanetParameters, DownloadDataset, FindExoplanetsByCondition
from .data_acquisition.jwst_proposals import FetchJWSTProposals, ClusterJWSTProposals, PredictObservationMode
from .data_acquisition.mast import (
    SearchMastJwstObservations,
    GetMastObservationProducts,
    DownloadMastJwstProducts,
    CrossmatchJwstToPlanets,
    AggregateJwstObservations,
    DownloadDemographicJwstProducts,
)
from .cluster.slurm_tools import WriteSlurmScript, SubmitSlurmJob, CheckSlurmJob
from .cluster.remote_ops import GetClusterPaths, UploadClusterFile, FetchClusterFile
from .chemistry.fastchem_tools import RunFastChemEquilibriumTool
from .magrathea.magrathea_tools import RunMagratheaMode0, RunMagratheaMode4
from .knowledge.carsen_tools import (
    SearchKnowledgeBase,
    ReadKnowledgeSource,
    FindKnowledgeSymbol,
    KnowledgeBaseInfo,
    GetRelatedSources,
    GetSourceMetadata,
    RefreshKnowledgeBase,
)
from .excalibur.excalibur_tools import (
    FindExcaliburTarget,
    CalculateExcaliburCrossSections,
    RunCerberusEquilibriumModel,
    RunCerberusFreeChemistryModel,
    SimulateArielObservation,
    ComputeLetheLightCurve,
)

__all__ = [
    'RunTaurexTransmissionModelTool',
    'RunTaurexEmissionModelTool',
    'SetTaurexPaths',
    'SimulateTaurexRetrieval',
    'WriteTaurexParameterFile',
    'GetExoplanetParameters',
    'DownloadDataset',
    'FindExoplanetsByCondition',
    'FetchJWSTProposals',
    'ClusterJWSTProposals',
    'PredictObservationMode',
    'WriteSlurmScript',
    'SubmitSlurmJob',
    'CheckSlurmJob',
    'GetClusterPaths',
    'UploadClusterFile',
    'FetchClusterFile',
    'RunFastChemEquilibriumTool',
    'RunMagratheaMode0',
    'RunMagratheaMode4',
    'SearchMastJwstObservations',
    'GetMastObservationProducts',
    'DownloadMastJwstProducts',
    'CrossmatchJwstToPlanets',
    'AggregateJwstObservations',
    'DownloadDemographicJwstProducts',
    'SearchKnowledgeBase',
    'ReadKnowledgeSource',
    'FindKnowledgeSymbol',
    'KnowledgeBaseInfo',
    'GetRelatedSources',
    'GetSourceMetadata',
    'RefreshKnowledgeBase',
    'FindExcaliburTarget',
    'CalculateExcaliburCrossSections',
    'RunCerberusEquilibriumModel',
    'RunCerberusFreeChemistryModel',
    'SimulateArielObservation',
    'ComputeLetheLightCurve',
]