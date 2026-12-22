# SPDX-License-Identifier: Apache-2.0
# Copyright © 2026 Norvitex OÜ (AltaStor.com)

"""File backups of Windows machines through their backup agent.

A file-backup job names one agent, the folders to back up and one repository. A run hands the agent an order with its
next report; the agent reads the folders, packs them into a tar archive and sends it to this server in parts, and the
server stores the archive in the repository's folder .abr-files and keeps the newest N of the job.
"""
