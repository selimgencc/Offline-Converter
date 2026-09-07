"""The ``offconv`` command line (Section 7).

:func:`offconv.cli.main.main` is the console-script entry point (``offconv``); ``python -m
offconv.cli`` is equivalent, while ``python -m offconv`` starts the GUI.  Nothing is re-exported
here on purpose: ``offconv.cli.main`` must stay the *module*, never a function that shadows it.
"""
