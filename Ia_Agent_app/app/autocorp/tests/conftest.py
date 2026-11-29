"""Les tests utilisent toujours la politique d'origine, jamais les réglages modifiés depuis l'interface."""
import os

os.environ["AUTOCORP_PRISTINE_POLICY"] = "1"
