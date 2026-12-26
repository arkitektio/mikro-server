"""What an MR sequence prepared the spins with, and how it read them, as DICOM names both."""

from enum import Enum


class Preparation(str, Enum):
    INVERSION = "INVERSION"  # (0018,9009) InversionRecovery
    SATURATION_RECOVERY = "SATURATION_RECOVERY"  # (0018,9024)
    T2_PREPARATION = "T2_PREPARATION"  # (0018,9021)
    FAT_SUPPRESSION = "FAT_SUPPRESSION"  # (0018,9025) SpectrallySelectedSuppression
    WATER_SUPPRESSION = "WATER_SUPPRESSION"  # (0018,9025)
    MAGNETIZATION_TRANSFER = "MAGNETIZATION_TRANSFER"  # (0018,9020)
    SPATIAL_SATURATION = "SPATIAL_SATURATION"  # (0018,9028) SpatialPresaturation
    TAGGING = "TAGGING"  # (0018,9019)
    LABELLING = "LABELLING"  # (0018,9250) ArterialSpinLabelingContrast


class Trajectory(str, Enum):
    RECTILINEAR = "RECTILINEAR"
    RADIAL = "RADIAL"
    SPIRAL = "SPIRAL"
