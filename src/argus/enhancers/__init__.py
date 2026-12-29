"""RGB-only FlowEpisode post-processing. Plugins never publish label files."""
from .backends import EnhanceFrame, EnhancedFrame, EpisodeEnhancer, register_backend
from .episode import enhance_episode, verify_enhancement

__all__ = [
    "EnhanceFrame", "EnhancedFrame", "EpisodeEnhancer", "register_backend",
    "enhance_episode", "verify_enhancement",
]
