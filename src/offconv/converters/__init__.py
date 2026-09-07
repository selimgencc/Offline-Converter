"""Converter modules; each exports ``CONVERTERS: list[type[Converter]]``.

:meth:`offconv.core.registry.ConverterRegistry.load` imports every module of
this package with :mod:`pkgutil` and collects their ``CONVERTERS`` lists.
"""
