"""The running app. start/connect.py fills these in once, when the app starts. Everybody else only reads them.

In:  nothing
Out: q, the older retrieval app with its chats and search. prior and prior_route, its own way to answer
"""
q = None                 # the retrieval app: q.store has the chats, q.research has the PDFs
prior = None             # its own answer function, still used for exact printed rows
prior_route = None       # its own router, still used for greetings and fixed messages
planner_home = {}        # the module that holds its question planner
