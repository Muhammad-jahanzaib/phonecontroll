/*
 * PhoneDesk Instagram Workflows tab.
 * Specialized interface for Instagram automation workflows, content templates,
 * and media status tracking.
 */
(function () {
    'use strict';

    const $ = (id) => document.getElementById(id);
    const state = { 
        built: false, 
        devices: [], 
        workflows: [], 
        templates: [],
        media: [],
        quotas: []
    };

    const PhoneDeskIGWorkflows = {
        start: function () {
            if (!state.built) {
                this.build();
                state.built = true;
            }
            this.refreshAll();
        },

        stop: function () {
            // Cleanup if needed
        },

        build: function () {
            const container = $('tab-ig-workflows');
            if (!container) return;

            container.innerHTML = `
                <div class="tab-content">
                    <h2>Instagram Workflows</h2>
                    
                    <div class="tab-sections">
                        <div class="tab-section">
                            <h3>Instagram Workflows</h3>
                            <div class="workflow-list" id="ig-workflow-list">
                                <div class="loading">Loading Instagram workflows...</div>
                            </div>
                        </div>

                        <div class="tab-section">
                            <h3>Text Templates</h3>
                            <button class="btn btn-primary" onclick="PhoneDeskIGWorkflows.showTemplateModal()">
                                + New Template
                            </button>
                            <div class="template-list" id="ig-template-list">
                                <div class="loading">Loading templates...</div>
                            </div>
                        </div>

                        <div class="tab-section">
                            <h3>Media Status</h3>
                            <div class="media-filters">
                                <select id="media-status-filter" onchange="PhoneDeskIGWorkflows.filterMedia()">
                                    <option value="">All Status</option>
                                    <option value="pending">Pending</option>
                                    <option value="sent">Sent</option>
                                    <option value="posted">Posted</option>
                                    <option value="archived">Archived</option>
                                    <option value="error">Error</option>
                                </select>
                            </div>
                            <div class="media-list" id="ig-media-list">
                                <div class="loading">Loading media...</div>
                            </div>
                        </div>

                        <div class="tab-section">
                            <h3>Daily Quotas</h3>
                            <div class="quota-list" id="ig-quota-list">
                                <div class="loading">Loading quotas...</div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Template Modal -->
                <div id="template-modal" class="modal" style="display: none;">
                    <div class="modal-content">
                        <h3>Create Text Template</h3>
                        <div class="modal-form">
                            <input type="text" id="template-name" placeholder="Template Name" class="modal-input">
                            <select id="template-category" class="modal-input">
                                <option value="caption">Caption</option>
                                <option value="comment">Comment</option>
                                <option value="hashtags">Hashtags</option>
                                <option value="bio">Bio</option>
                            </select>
                            <textarea id="template-content" placeholder="Template Content" class="modal-input" rows="4"></textarea>
                        </div>
                        <div class="modal-buttons">
                            <button onclick="PhoneDeskIGWorkflows.saveTemplate()">Save</button>
                            <button onclick="PhoneDeskIGWorkflows.closeTemplateModal()" class="btn-secondary">Cancel</button>
                        </div>
                    </div>
                </div>
            `;
        },

        refreshAll: function () {
            this.refreshWorkflows();
            this.refreshTemplates();
            this.refreshMedia();
            this.refreshQuotas();
        },

        refreshWorkflows: function () {
            api('GET', '/api/ig/workflows')
                .then(data => {
                    state.workflows = data.workflows || [];
                    this.renderWorkflows();
                })
                .catch(error => {
                    console.error('Error fetching IG workflows:', error);
                    $('ig-workflow-list').innerHTML = '<div class="error">Error loading workflows</div>';
                });
        },

        refreshTemplates: function () {
            api('GET', '/api/ig/text-templates')
                .then(data => {
                    state.templates = data.templates || [];
                    this.renderTemplates();
                })
                .catch(error => {
                    console.error('Error fetching templates:', error);
                    $('ig-template-list').innerHTML = '<div class="error">Error loading templates</div>';
                });
        },

        refreshMedia: function () {
            const statusFilter = $('media-status-filter').value;
            const url = statusFilter ? `/api/ig/media?status=${statusFilter}` : '/api/ig/media';
            
            api('GET', url)
                .then(data => {
                    state.media = data.media || [];
                    this.renderMedia();
                })
                .catch(error => {
                    console.error('Error fetching media:', error);
                    $('ig-media-list').innerHTML = '<div class="error">Error loading media</div>';
                });
        },

        refreshQuotas: function () {
            api('GET', '/api/ig/quotas')
                .then(data => {
                    state.quotas = data.quotas || [];
                    this.renderQuotas();
                })
                .catch(error => {
                    console.error('Error fetching quotas:', error);
                    $('ig-quota-list').innerHTML = '<div class="error">Error loading quotas</div>';
                });
        },

        renderWorkflows: function () {
            const container = $('ig-workflow-list');
            if (!container) return;

            if (state.workflows.length === 0) {
                container.innerHTML = '<div class="empty">No Instagram workflows found</div>';
                return;
            }

            container.innerHTML = state.workflows.map(workflow => `
                <div class="workflow-item">
                    <div class="workflow-header">
                        <h4>${workflow.name}</h4>
                        <span class="workflow-steps">${workflow.step_count} steps</span>
                    </div>
                    <p class="workflow-description">${workflow.description}</p>
                    <div class="workflow-actions">
                        <button class="btn btn-primary" onclick="PhoneDeskAutomation.runWorkflow('${workflow.name}')">
                            Run Now
                        </button>
                    </div>
                </div>
            `).join('');
        },

        renderTemplates: function () {
            const container = $('ig-template-list');
            if (!container) return;

            if (state.templates.length === 0) {
                container.innerHTML = '<div class="empty">No templates found</div>';
                return;
            }

            const grouped = state.templates.reduce((acc, template) => {
                if (!acc[template.category]) acc[template.category] = [];
                acc[template.category].push(template);
                return acc;
            }, {});

            container.innerHTML = Object.entries(grouped).map(([category, templates]) => `
                <div class="template-category">
                    <h4>${category.charAt(0).toUpperCase() + category.slice(1)}</h4>
                    ${templates.map(template => `
                        <div class="template-item">
                            <div class="template-header">
                                <strong>${template.name}</strong>
                                <div class="template-actions">
                                    <button class="btn btn-sm" onclick="PhoneDeskIGWorkflows.editTemplate(${template.id})">Edit</button>
                                    <button class="btn btn-sm btn-danger" onclick="PhoneDeskIGWorkflows.deleteTemplate(${template.id})">Delete</button>
                                </div>
                            </div>
                            <div class="template-content">${template.content}</div>
                        </div>
                    `).join('')}
                </div>
            `).join('');
        },

        renderMedia: function () {
            const container = $('ig-media-list');
            if (!container) return;

            if (state.media.length === 0) {
                container.innerHTML = '<div class="empty">No media files found</div>';
                return;
            }

            container.innerHTML = state.media.map(media => `
                <div class="media-item media-${media.status}">
                    <div class="media-header">
                        <strong>${media.filename}</strong>
                        <span class="media-status-badge">${media.status}</span>
                    </div>
                    <div class="media-details">
                        <div>Type: ${media.media_type}</div>
                        ${media.caption ? `<div>Caption: ${media.caption}</div>` : ''}
                        ${media.hashtags ? `<div>Hashtags: ${media.hashtags}</div>` : ''}
                        ${media.posted_at ? `<div>Posted: ${new Date(media.posted_at).toLocaleString()}</div>` : ''}
                        ${media.error_message ? `<div class="error">Error: ${media.error_message}</div>` : ''}
                    </div>
                </div>
            `).join('');
        },

        renderQuotas: function () {
            const container = $('ig-quota-list');
            if (!container) return;

            if (state.quotas.length === 0) {
                container.innerHTML = '<div class="empty">No quota data found</div>';
                return;
            }

            container.innerHTML = state.quotas.map(quota => `
                <div class="quota-item">
                    <div class="quota-header">
                        <strong>${quota.workflow_name}</strong>
                        <span class="quota-device">${quota.device_serial}</span>
                    </div>
                    <div class="quota-progress">
                        <div class="progress-bar">
                            <div class="progress-fill" style="width: ${(quota.actions_count / quota.max_actions) * 100}%"></div>
                        </div>
                        <div class="quota-text">
                            ${quota.actions_count} / ${quota.max_actions} actions today
                        </div>
                    </div>
                </div>
            `).join('');
        },

        showTemplateModal: function (template = null) {
            const modal = $('template-modal');
            if (template) {
                $('template-name').value = template.name;
                $('template-category').value = template.category;
                $('template-content').value = template.content;
            } else {
                $('template-name').value = '';
                $('template-category').value = 'caption';
                $('template-content').value = '';
            }
            modal.style.display = 'block';
        },

        closeTemplateModal: function () {
            $('template-modal').style.display = 'none';
        },

        saveTemplate: function () {
            const template = {
                name: $('template-name').value,
                category: $('template-category').value,
                content: $('template-content').value
            };

            if (!template.name || !template.content) {
                toast('Name and content are required', 'error');
                return;
            }

            api('POST', '/api/ig/text-templates', template)
                .then(() => {
                    toast('Template saved successfully');
                    this.closeTemplateModal();
                    this.refreshTemplates();
                })
                .catch(error => {
                    toast('Error saving template: ' + error, 'error');
                });
        },

        editTemplate: function (templateId) {
            const template = state.templates.find(t => t.id === templateId);
            if (template) {
                this.showTemplateModal(template);
            }
        },

        deleteTemplate: function (templateId) {
            if (confirm('Are you sure you want to delete this template?')) {
                api('DELETE', `/api/ig/text-templates/${templateId}`)
                    .then(() => {
                        toast('Template deleted successfully');
                        this.refreshTemplates();
                    })
                    .catch(error => {
                        toast('Error deleting template: ' + error, 'error');
                    });
            }
        },

        filterMedia: function () {
            this.refreshMedia();
        }
    };

    window.PhoneDeskIGWorkflows = PhoneDeskIGWorkflows;
})();