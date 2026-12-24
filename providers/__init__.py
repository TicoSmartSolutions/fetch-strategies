"""Provider adapters: one folder per provider family and the registry that resolves them.

To add a provider, create its folder (adapters and a ``FetcherFamily``) and add its factory to
``providers.registry.FAMILY_FACTORIES``. Nothing else changes (RNF-8).
"""
