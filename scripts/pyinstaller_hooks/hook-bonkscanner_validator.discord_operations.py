"""Include only the enrolled profiles read by this optional Observer module."""
from pathlib import Path

from PyInstaller.utils.hooks import get_module_file_attribute

# Resolve the module selected by Analysis, including its configured search paths.
# This hook runs only when discord_operations is included in the dependency graph.
module_file = Path(get_module_file_attribute('bonkscanner_validator.discord_operations'))
profiles = module_file.with_name('discord_enrolled_profiles.json')
if not profiles.is_file():
    raise FileNotFoundError('Selected Observer is missing discord_enrolled_profiles.json')

datas = [(str(profiles), 'bonkscanner_validator')]
