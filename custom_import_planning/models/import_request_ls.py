from odoo import models, fields, api, _
from odoo.exceptions import ValidationError, UserError
import logging
_logger = logging.getLogger(__name__)

class ImportRequestLS(models.Model):
    _name = 'import.request.ls'
    _description = 'Realisasi LS & Logistik Shipment'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    # === HEADER LS ===
    name = fields.Char('Ref Internal', default='New', copy=False, readonly=True)
    
    # [AUTO-SYNC] Field ini akan otomatis terisi jika user mengetik di Tabel Dokumen
    ls_number = fields.Char('Nomor LS', tracking=True)
    ls_date = fields.Date('Tanggal LS', tracking=True)
    
    # Trigger onchange saat field ini diisi
    request_id = fields.Many2one('import.request', string='Ref VO', required=True, ondelete='cascade')
    
    master_invoice_id = fields.Many2one(related='request_id.master_invoice_id', string='Master Invoice', store=True, readonly=True)
    
    # [NEW] LOGIKA PARTIAL INVOICE
    invoice_scope = fields.Selection(related='master_invoice_id.invoice_scope', string='Scope Invoice', readonly=True)
    partial_invoice_id = fields.Many2one('master.invoice', string='Partial Invoice',
                                         domain="[('parent_id', '=', master_invoice_id), ('invoice_scope', '=', 'partial'), ('state', '=', 'posted')]",
                                         help="Pilih Invoice Parsial yang akan dikirim pada shipment ini.")

    partner_id = fields.Many2one(related='request_id.partner_id', string='Importir', store=True)
    supplier_id = fields.Many2one(related='request_id.supplier_id', string='Supplier', store=True)
    
    state = fields.Selection([
        ('draft', 'Draft'),
        ('submitted', 'Submitted'),
        ('in_progress', 'In Progress'),
        ('checked', 'Checked'),
        ('submission', 'Submission Surveyor'),
        ('approved', 'LS Approved'),
        ('rejected', 'Rejected'),
        ('revision', 'Revisi'),
        ('done', 'Job Created'),
    ], string='Status LS', default='draft', tracking=True)
    
    is_extra = fields.Boolean('Status Susulan', default=False, readonly=True, copy=False)
    is_last_ls = fields.Boolean('Ini LS Terakhir?', default=False, 
                                help="Jika dicentang & Approved, sisa saldo VO akan ditutup.")

    # === PIHAK EKSEKUSI ===
    ppjk_id = fields.Many2one('import.partner', string='PPJK', domain=[('type','=','ppjk')])
    plb_owner_id = fields.Many2one('import.partner', string='Pengusaha PLB', domain=[('type','=','plb')])
    owner_id = fields.Many2one('import.partner', string='Pemilik Barang', domain=[('type','=','importir')])
    office_id = fields.Many2one('import.office', string='KPPBC Pengawas')
    
    doc_type = fields.Selection([
        ('20', 'BC 2.0 - Impor Umum'),
        ('16', 'BC 1.6 - Masuk PLB'),
        ('28', 'BC 2.8 - Keluar PLB Lokal'),
        ('33', 'BC 3.3 - Keluar PLB Ekspor'),
        ('331', 'P3BET - Konsolidasi')
    ], string='Tipe Dokumen BC', default='28')

    # === LOGISTIK (PER SHIPMENT) ===
    loading_port_id = fields.Many2one('import.port', string='Pelabuhan Muat')
    discharge_port_id = fields.Many2one('import.port', string='Pelabuhan Bongkar')
    transport_mode_id = fields.Many2one('import.reference', string='Cara Angkut', domain=[('category','=','transport')])
    vessel_name = fields.Char('Nama Sarana (Kapal/Flight)')
    voyage_no = fields.Char('No. Voyage / Flight')
    arrival_date_eta = fields.Date('Perkiraan Tiba (ETA)')

    # === KEUANGAN (PER SHIPMENT) ===
    valuta_id = fields.Many2one(related='request_id.valuta_id', string='Mata Uang', readonly=True)
    ndpbm = fields.Float('NDPBM (Kurs Pajak)', digits=(12, 4), default=1.0)
    
    cif = fields.Float('Total CIF (Shipment)', help="Nilai Invoice untuk shipment ini")
    freight = fields.Float('Freight')
    insurance = fields.Float('Asuransi')

    # === DATA FISIK (PER SHIPMENT) ===
    package_qty = fields.Integer('Jml Kemasan (Total)')
    package_type_id = fields.Many2one('import.reference', string='Jenis Kemasan', domain=[('category','=','packaging')])

    total_netto = fields.Float('Total Netto (Kg)', compute='_compute_totals', store=True)
    total_bruto = fields.Float('Total Bruto (Kg)', compute='_compute_totals', store=True)
    total_volume = fields.Float('Total Volume (m3)', compute='_compute_totals', store=True)
    
    # === RELASI DETIL ===
    line_ids = fields.One2many('import.request.ls.line', 'ls_id', string='Barang Shipment')
    container_ids = fields.One2many('import.request.container', 'ls_id', string='Kontainer')
    ceisa_doc_ids = fields.One2many('import.request.document', 'ls_id', string='Dokumen Pelengkap')
    
    job_count = fields.Integer(compute='_compute_job_count', string='Job Count')

    # =========================================================
    #  [NEW] AUTO-SYNC DOKUMEN -> HEADER (REALTIME)
    # =========================================================
    @api.onchange('ceisa_doc_ids')
    def _onchange_ceisa_doc_ids(self):
        """
        Logika Cerdas: 
        Saat user mengetik No/Tgl Dokumen di baris 'Laporan Surveyor',
        sistem langsung mencopy data tersebut ke Header LS.
        """
        for doc in self.ceisa_doc_ids:
            if doc.type_id and doc.type_id.name:
                name = doc.type_id.name.upper()
                # Cek apakah ini dokumen LS / Surveyor
                if 'LS' in name or 'SURVEYOR' in name or 'LAPORAN' in name:
                    # Jika user mengisi nomor, copy ke header
                    if doc.doc_no:
                        self.ls_number = doc.doc_no
                    
                    # Jika user mengisi tanggal, copy ke header
                    if doc.doc_date:
                        self.ls_date = doc.doc_date
                    
                    # Berhenti di dokumen pertama yang cocok (Prioritas)
                    break

    # =========================================================
    #  HELPER FUNCTION: TARIK DATA DARI VO (Reusable)
    #  [UPDATED] Support Partial Invoice Selection
    # =========================================================
    def _get_data_from_vo(self, vo, specific_invoice=False):
        vals = {}
        if not vo:
            return vals

        # Tentukan Sumber Data (Master atau Partial?)
        # Jika specific_invoice ada (Partial Invoice), pakai itu.
        # Jika tidak, pakai Master Invoice dari VO.
        inv = specific_invoice or vo.master_invoice_id

        # A. Header (Data Umum & Logistik)
        if inv:
            vals['owner_id'] = inv.owner_id.id
            vals['office_id'] = inv.office_id.id
            vals['loading_port_id'] = inv.loading_port_id.id
            vals['discharge_port_id'] = inv.discharge_port_id.id
            
            # Nilai Uang & Fisik diambil dari Invoice yang terpilih (Bisa Master/Partial)
            vals['freight'] = inv.freight
            vals['insurance'] = inv.insurance
            vals['cif'] = inv.cif
            vals['ndpbm'] = inv.ndpbm
            vals['package_qty'] = inv.package_qty
            vals['package_type_id'] = inv.package_type_id.id

        if vo.shipment_type == 'full':
            vals['is_last_ls'] = True

        # B. Dokumen (Selalu dari VO + Template)
        # Note: Kita hanya generate dokumen jika belum ada di context/form
        doc_lines = []
        existing_type_ids = [] 
        for doc in vo.doc_ids:
            if doc.file_upload: 
                doc_lines.append((0, 0, {
                    'type_id': doc.type_id.id,
                    'doc_no': doc.doc_no,
                    'doc_date': doc.doc_date,
                    'file_upload': doc.file_upload,
                    'file_name': doc.file_name,
                    'send_to_pib': True 
                }))
                existing_type_ids.append(doc.type_id.id)
        
        ls_template_docs = self.env['import.reference'].search([
            ('category', '=', 'doc_type'),
            ('required_stage', 'in', ['submit_ls', 'confirm_ls']) 
        ])
        for ldoc in ls_template_docs:
            if ldoc.id not in existing_type_ids:
                doc_lines.append((0, 0, {
                    'type_id': ldoc.id,
                    'send_to_pib': ldoc.is_pib_default 
                }))
        vals['ceisa_doc_ids'] = doc_lines

        # C. Barang (Complex Logic)
        lines = []
        for line in vo.line_ids:
            # 1. Cek Sisa Jatah VO (Logic Lama - Tetap Berlaku sebagai Batas Atas)
            domain = [
                ('request_line_id', '=', line.id),
                ('ls_id.state', '!=', 'rejected')
            ]
            if isinstance(self.id, int):
                domain.append(('ls_id', '!=', self.id))

            previous_ls_lines = self.env['import.request.ls.line'].search(domain)
            total_used_ceisa = sum(previous_ls_lines.mapped('qty_realization'))
            remaining_ceisa = line.qty_ceisa - total_used_ceisa
            
            if remaining_ceisa <= 0.001:
                continue

            # 2. Tentukan Qty Realisasi berdasarkan Invoice yang dipilih
            
            # Case 1: Partial Invoice (Mode Twin Model)
            if specific_invoice:
                # Cari barang yang sama di Partial Invoice (Match by Product)
                # Gunakan filter yang ketat agar tidak salah ambil
                match_inv_line = specific_invoice.line_ids.filtered(
                    lambda l: l.product_id.id == line.product_id.id
                )
                
                # Jika barang VO tidak ada di Partial Invoice ini, SKIP (Jangan dimasukkan LS)
                if not match_inv_line:
                    continue
                
                # Jika ada, ambil Qty dari Partial Invoice
                target_qty_invoice = sum(match_inv_line.mapped('qty_invoice'))
                target_qty_ceisa = target_qty_invoice * (line.conversion_value or 1.0)
                
                # Logic Fisik dari Partial Inv Line
                # Ambil data dari line pertama yg match (biasanya cuma 1)
                inv_line_ref = match_inv_line[0]
                
                netto_prop = inv_line_ref.netto
                bruto_prop = inv_line_ref.bruto
                volume_prop = inv_line_ref.volume
                pkg_prop = inv_line_ref.package_qty
                pkg_type = inv_line_ref.package_type_id.id

            # Case 2: Master Invoice / One-Time (Logic Lama - Proporsional Sisa)
            else:
                target_qty_ceisa = remaining_ceisa # Default ambil semua sisanya
                target_qty_invoice = 0
                if line.conversion_value:
                    target_qty_invoice = target_qty_ceisa / line.conversion_value
                
                # Hitung Proporsional dari Master
                inv_master = vo.master_invoice_id
                inv_line_master = inv_master.line_ids.filtered(lambda l: l.product_id.id == line.product_id.id)
                if len(inv_line_master) > 1: inv_line_master = inv_line_master[0]

                netto_prop = 0
                bruto_prop = 0
                volume_prop = 0
                pkg_prop = 0
                pkg_type = False

                if inv_line_master:
                    ratio = 0
                    if inv_line_master.qty_invoice > 0:
                        ratio = target_qty_invoice / inv_line_master.qty_invoice
                    
                    netto_prop = inv_line_master.netto * ratio
                    bruto_prop = inv_line_master.bruto * ratio
                    volume_prop = inv_line_master.volume * ratio
                    pkg_prop = int(inv_line_master.package_qty * ratio)
                    pkg_type = inv_line_master.package_type_id.id
                else:
                    if line.uom_ceisa_id.code in ['KGM', 'KG']:
                        netto_prop = target_qty_ceisa

            # 3. Append ke Lines
            lines.append((0, 0, {
                'request_line_id': line.id,
                'qty_realization': target_qty_ceisa, 
                'qty_invoice': target_qty_invoice,
                'price_unit': line.price_unit,
                'netto': netto_prop,
                'bruto': bruto_prop,
                'volume': volume_prop,
                'package_qty': pkg_prop,
                'package_id': pkg_type
            }))
        
        vals['line_ids'] = lines
        return vals

    # =========================================================
    #  A. LOGIC SAAT MEMBUKA FORM (DEFAULT GET)
    # =========================================================
    @api.model
    def default_get(self, fields_list):
        res = super(ImportRequestLS, self).default_get(fields_list)
        request_id = self.env.context.get('default_request_id')
        if request_id:
            vo = self.env['import.request'].browse(request_id)
            # Default awal: Ambil dari Master.
            # Jika user nanti pilih Partial, data akan direplace via onchange.
            data = self._get_data_from_vo(vo)
            for k, v in data.items():
                if k in fields_list or k in ['line_ids', 'ceisa_doc_ids']: 
                    res[k] = v
        return res

    # =========================================================
    #  B. LOGIC SAAT USER GANTI VO DI FORM (ONCHANGE)
    # =========================================================
    @api.onchange('request_id')
    def _onchange_request_id(self):
        if not self.request_id:
            return
        
        # Reset Partial Invoice jika ganti VO
        self.partial_invoice_id = False
        
        # Tarik data default (Master)
        data = self._get_data_from_vo(self.request_id)
        
        self._apply_data_from_vo(data)

    # [NEW] ONCHANGE PARTIAL INVOICE
    @api.onchange('partial_invoice_id')
    def _onchange_partial_invoice_id(self):
        if not self.request_id:
            return
        
        if self.partial_invoice_id:
            # Jika user memilih Partial Invoice, tarik data KHUSUS dari invoice tsb
            data = self._get_data_from_vo(self.request_id, specific_invoice=self.partial_invoice_id)
            
            # Kita replace line_ids yang lama dengan yang baru (dari partial)
            # Gunakan command (5,0,0) untuk clear all, lalu (0,0,x) untuk add
            if 'line_ids' in data:
                self.line_ids = [(5, 0, 0)] + data['line_ids']
            
            # Update Header juga (Freight, CIF, Kemasan parsial)
            self.freight = data.get('freight', 0)
            self.insurance = data.get('insurance', 0)
            self.cif = data.get('cif', 0)
            self.package_qty = data.get('package_qty', 0)
            self.package_type_id = data.get('package_type_id', False)
        
        else:
            # Jika user menghapus pilihan Partial Invoice (kembali ke kosong)
            # Balikkan ke data Master (Default Sisa VO)
            if self.invoice_scope == 'master':
                # Opsional: Bisa dikosongkan atau ditarik semua sisa. 
                # Kita tarik ulang default VO sisa.
                data = self._get_data_from_vo(self.request_id)
                if 'line_ids' in data:
                     self.line_ids = [(5, 0, 0)] + data['line_ids']

    def _apply_data_from_vo(self, data):
        """ Helper untuk assign data ke field self """
        self.owner_id = data.get('owner_id')
        self.office_id = data.get('office_id')
        self.loading_port_id = data.get('loading_port_id')
        self.discharge_port_id = data.get('discharge_port_id')
        self.freight = data.get('freight')
        self.insurance = data.get('insurance')
        self.cif = data.get('cif')
        self.ndpbm = data.get('ndpbm')
        self.package_qty = data.get('package_qty')
        self.package_type_id = data.get('package_type_id')
        self.is_last_ls = data.get('is_last_ls')

        if 'ceisa_doc_ids' in data:
            self.ceisa_doc_ids = [(5, 0, 0)] + data['ceisa_doc_ids']
        if 'line_ids' in data:
            self.line_ids = [(5, 0, 0)] + data['line_ids']

    # =========================================================
    #  C. LOGIC SAAT SIMPAN (CREATE)
    # =========================================================
    @api.model
    def create(self, vals):
        request_id = vals.get('request_id') or self.env.context.get('default_request_id')
        
        # [NEW] Handle Partial Invoice selection in Create
        partial_inv_id = vals.get('partial_invoice_id')
        specific_invoice = False
        if partial_inv_id:
            specific_invoice = self.env['master.invoice'].browse(partial_inv_id)

        needs_repair = False
        if 'line_ids' in vals and request_id:
            for cmd in vals['line_ids']:
                if len(cmd) == 3 and cmd[0] == 0:
                    line_data = cmd[2]
                    if not line_data.get('request_line_id'):
                        needs_repair = True
                        break
        
        if (request_id and ('line_ids' not in vals or needs_repair)):
            vo = self.env['import.request'].browse(request_id)
            data = self._get_data_from_vo(vo, specific_invoice=specific_invoice)
            
            vals['line_ids'] = data.get('line_ids', [])
            
            header_fields = ['owner_id', 'office_id', 'loading_port_id', 'discharge_port_id',
                             'freight', 'insurance', 'cif', 'ndpbm', 'package_qty', 'package_type_id', 'is_last_ls']
            for field in header_fields:
                if field not in vals and field in data:
                    vals[field] = data[field]
            
            if 'ceisa_doc_ids' not in vals:
                vals['ceisa_doc_ids'] = data.get('ceisa_doc_ids', [])

        if vals.get('name', 'New') == 'New':
            if request_id:
                vo = self.env['import.request'].browse(request_id)
                last_ls = self.search([
                    ('request_id', '=', request_id),
                    ('name', 'like', f"{vo.name}-%") 
                ], order='name desc', limit=1)
                
                if last_ls:
                    try:
                        last_number = int(last_ls.name.split('-')[-1])
                        seq_number = last_number + 1
                    except ValueError:
                        seq_number = 1
                else:
                    seq_number = 1
                vals['name'] = f"{vo.name}-{seq_number:02d}"
            else:
                vals['name'] = self.env['ir.sequence'].next_by_code('import.request.ls') or 'New'

        res = super(ImportRequestLS, self).create(vals)
        res._generate_mandatory_documents()
        return res

    # =========================================================
    #  SMART BUTTONS ACTIONS
    # =========================================================
    def _compute_job_count(self):
        for rec in self:
            rec.job_count = self.env['import.job'].search_count([('ls_id', '=', rec.id)])

    def action_view_job(self):
        self.ensure_one()
        return {
            'name': 'Job Orders',
            'type': 'ir.actions.act_window',
            'res_model': 'import.job',
            'view_mode': 'tree,form',
            'domain': [('ls_id', '=', self.id)],
            'context': {'default_ls_id': self.id},
        }

    def action_view_vo(self):
        self.ensure_one()
        return {
            'name': 'Import Request (VO)',
            'type': 'ir.actions.act_window',
            'res_model': 'import.request',
            'view_mode': 'form',
            'res_id': self.request_id.id,
        }

    def action_view_invoice(self):
        self.ensure_one()
        if not self.master_invoice_id:
            return
        
        # [UPDATED] Redirect ke Partial Invoice jika ada, kalau tidak ke Master
        target_id = self.partial_invoice_id.id if self.partial_invoice_id else self.master_invoice_id.id
        
        return {
            'name': 'Commercial Invoice',
            'type': 'ir.actions.act_window',
            'res_model': 'master.invoice',
            'view_mode': 'form',
            'res_id': target_id,
        }
    
    @api.depends('line_ids.netto', 'line_ids.bruto', 'line_ids.volume')
    def _compute_totals(self):
        for rec in self:
            rec.total_netto = sum(rec.line_ids.mapped('netto'))
            rec.total_bruto = sum(rec.line_ids.mapped('bruto'))
            rec.total_volume = sum(rec.line_ids.mapped('volume'))
            
    def _generate_mandatory_documents(self):
        doc_types = self.env['import.reference'].search([
            ('category', '=', 'doc_type'),
            ('required_stage', 'in', ['submit_ls', 'confirm_ls']) 
        ])
        for doc_type in doc_types:
            existing = self.ceisa_doc_ids.filtered(lambda d: d.type_id == doc_type)
            if not existing:
                self.env['import.request.document'].create({
                    'ls_id': self.id,
                    'type_id': doc_type.id,
                    'send_to_pib': doc_type.is_pib_default
                })

    def check_document_completeness(self, target_stage):
        missing_docs = []
        for doc in self.ceisa_doc_ids:
            if doc.type_id.required_stage == target_stage and not doc.file_upload:
                missing_docs.append(doc.type_id.name)
        if missing_docs:
            raise ValidationError(f"Dokumen berikut WAJIB diupload untuk tahap ini:\n- " + "\n- ".join(missing_docs))
    
    def action_submit(self):
        if not self.line_ids:
            raise ValidationError("Mohon isi detail barang terlebih dahulu.")
        
        # [NEW] Validasi Wajib Pilih Partial Invoice
        if self.invoice_scope == 'master' and not self.partial_invoice_id:
             raise UserError("Master Invoice ini menggunakan mode 'Partial'.\nAnda WAJIB memilih dokumen 'Partial Invoice' sebelum melakukan Submit.")

        self.check_document_completeness('submit_ls')
        self.state = 'submitted'
    
    def action_start_review(self):
        self.state = 'in_progress'

    def action_ask_revision(self):
        self.state = 'revision'

    def action_validate_internal(self):
        self.state = 'checked'

    def action_submit_surveyor(self):
        self.state = 'submission'

    def action_approve(self):
        self.check_document_completeness('confirm_ls')
        
        # [NEW] Double Check
        if self.invoice_scope == 'master' and not self.partial_invoice_id:
             raise UserError("Wajib memilih 'Partial Invoice'!")

        candidates = self.ceisa_doc_ids.filtered(lambda d: d.doc_no and d.type_id.required_stage == 'confirm_ls')
        target_doc = False
        for doc in candidates:
            doc_name = doc.type_id.name.upper()
            if 'LS' in doc_name or 'SURVEYOR' in doc_name:
                target_doc = doc
                break
        if not target_doc and candidates:
            target_doc = candidates[0]
        if target_doc:
            self.ls_number = target_doc.doc_no
            self.ls_date = target_doc.doc_date or fields.Date.today()
        if not self.ls_number:
             raise ValidationError("Gagal Approve! Mohon isi 'Nomor Dokumen' pada tabel dokumen pendukung.")
        self.state = 'approved'
        
        # Generate Job Order Docs
        job_docs = self.env['import.reference'].search([('category', '=', 'doc_type'), ('required_stage', '=', 'generate_job')])
        existing_ids = self.ceisa_doc_ids.mapped('type_id.id')
        for jdoc in job_docs:
            if jdoc.id not in existing_ids:
                self.env['import.request.document'].create({
                    'ls_id': self.id,
                    'type_id': jdoc.id,
                    'doc_no': False,
                    'doc_date': False,
                    'send_to_pib': jdoc.is_pib_default 
                })
        
    def action_reject(self):
        self.state = 'rejected'

    def action_reset_draft(self):
        if self.state in ['approved', 'done']:
            raise UserError("Tidak bisa Reset to Draft karena dokumen sudah Final/Selesai.")
        if self.job_count > 0:
            raise UserError(f"Gagal Reset! Sudah ada {self.job_count} Job Order terkait. Mohon batalkan dulu.")
        self.state = 'draft'

    def action_update_kurs(self):
        self.ensure_one()
        if not self.valuta_id:
            raise UserError("Harap pilih Mata Uang di Header VO terlebih dahulu.")
        if self.valuta_id.code == 'IDR':
            self.ndpbm = 1.0
            return
        target_date = fields.Date.context_today(self)
        rate_line = self.env['import.kurs.kemenkeu.line'].search([
            ('valuta_id', '=', self.valuta_id.id),
            ('state', '=', 'confirmed'),
            ('start_date', '<=', target_date),
            ('end_date', '>=', target_date)
        ], limit=1, order='id desc')
        if rate_line:
            self.ndpbm = rate_line.rate
        else:
            raise UserError(f"Data Kurs Pajak tidak ditemukan untuk tanggal {target_date}.")

    def action_generate_job(self):
        self.ensure_one()
        self.check_document_completeness('generate_job')
        errors = []
        total_netto_ls = sum(self.line_ids.mapped('netto'))
        if total_netto_ls <= 0: errors.append("- Total Netto (Kg) belum terisi")
        if not self.office_id: errors.append("- KPPBC Pengawas wajib dipilih")
        if errors: raise ValidationError("DATA BELUM LENGKAP!\n" + "\n".join(errors))

        job_vals = {
            'state': 'draft', 'ls_id': self.id, 
            'importir_id': self.partner_id.id, 'supplier_id': self.supplier_id.id,
            'ppjk_id': self.ppjk_id.id, 'plb_owner_id': self.plb_owner_id.id, 'owner_id': self.owner_id.id,         
            'doc_type': self.doc_type, 'office_id': self.office_id.id,
            'loading_port_id': self.loading_port_id.id, 'discharge_port_id': self.discharge_port_id.id,
            'transport_mode_id': self.transport_mode_id.id, 'vessel_name': self.vessel_name,
            'voyage_no': self.voyage_no, 'arrival_date_eta': self.arrival_date_eta,
            'valuta_id': self.valuta_id.id, 'ndpbm': self.ndpbm,
            'cif': self.cif, 'freight': self.freight, 'insurance': self.insurance,
            'bruto_total': self.total_bruto, 'netto_total': total_netto_ls,
        }
        new_job = self.env['import.job'].create(job_vals)
        
        for line in self.line_ids:
            self.env['import.job.line'].create({
                'job_id': new_job.id, 'product_id': line.product_id.id,
                'description': line.description, 'hs_code': line.hs_code, 'brand': line.brand,
                'conversion_id': line.conversion_id.id, 'qty': line.qty_realization, 'uom_id': line.uom_id.id, 
                'qty_invoice': line.qty_invoice, 'uom_invoice_id': line.uom_invoice_id.id, 'price_unit' : line.price_unit,
                'netto': line.netto, 'bruto': line.bruto, 'volume': line.volume,
                'packaging_qty': line.package_qty, 'packaging_id': line.package_id.id,
            })
        for cont in self.container_ids:
            self.env['import.job.container'].create({
                'job_id': new_job.id, 'container_no': cont.container_no, 'seal_no': cont.seal_no,
                'size_id': cont.size_id.id, 'type_id': cont.type_id.id,
            })
        for doc in self.ceisa_doc_ids.filtered(lambda x: x.send_to_pib and x.file_upload):
            self.env['import.job.document'].create({
                'job_id': new_job.id, 'type_id': doc.type_id.id, 'doc_no': doc.doc_no,
                'doc_date': doc.doc_date, 'file_upload': doc.file_upload, 'file_name': doc.file_name,
            })
        self.write({'state': 'done'})
        return {
            'name': 'Job Order (PIB)', 'type': 'ir.actions.act_window', 'res_model': 'import.job',
            'view_mode': 'form', 'res_id': new_job.id, 'target': 'current',
        }


class ImportRequestLSLine(models.Model):
    _name = 'import.request.ls.line'
    _description = 'Detail Barang LS'

    ls_id = fields.Many2one('import.request.ls', string='LS Ref', required=True, ondelete='cascade')
    request_line_id = fields.Many2one('import.request.line', string='Ref Barang VO', required=True)
    
    # === IDENTITAS ===
    product_id = fields.Many2one(related='request_line_id.product_id', store=True)
    hs_code = fields.Char(related='request_line_id.hs_code', string='HS Code', readonly=True)
    description = fields.Char(related='request_line_id.description', string='Uraian', readonly=True)
    brand = fields.Char(related='request_line_id.brand', string='Merk', readonly=True)
    origin_country_id = fields.Many2one(related='request_line_id.origin_country_id', string='Negara Asal', readonly=True)

    conversion_id = fields.Many2one(related='request_line_id.conversion_id', string='Standar Konversi', store=True, readonly=True)
    conversion_value = fields.Float(related='request_line_id.conversion_value', string='Faktor', readonly=True)
    
    # === INPUT FLEKSIBEL ===
    qty_invoice = fields.Float('Qty Inv (Parsial)', required=True, default=0.0)
    uom_invoice_id = fields.Many2one(related='request_line_id.uom_invoice_id', string='Sat. Inv', readonly=True)
    price_unit = fields.Float('Harga Satuan')
    
    qty_realization = fields.Float('Qty Ceisa (LS)', required=True, default=0.0)
    uom_id = fields.Many2one(related='request_line_id.uom_ceisa_id', string='Sat. Ceisa', readonly=True)

    # === FISIK ===
    netto = fields.Float('Netto (Kg)', default=0.0)
    bruto = fields.Float('Bruto (Kg)', default=0.0)
    volume = fields.Float('Volume (m3)', default=0.0)

    package_qty = fields.Integer('Jml Kemasan')
    package_id = fields.Many2one('import.reference', string='Jenis Kemasan', domain=[('category','=','packaging')])

    @api.onchange('qty_invoice')
    def _onchange_qty_invoice(self):
        if self.qty_invoice and self.conversion_value:
            self.qty_realization = self.qty_invoice * self.conversion_value
            if self.uom_id.code in ['KGM', 'KG']:
                self.netto = self.qty_realization

    @api.onchange('qty_realization')
    def _onchange_qty_realization(self):
        if self.uom_id.code in ['KGM', 'KG']:
            self.netto = self.qty_realization

class ImportRequestContainer(models.Model):
    _name = 'import.request.container'
    _description = 'Detail Kontainer LS'
    ls_id = fields.Many2one('import.request.ls', string='LS Ref', ondelete='cascade')
    container_no = fields.Char('Nomor Kontainer', required=True)
    seal_no = fields.Char('Nomor Seal')
    size_id = fields.Many2one('import.reference', string='Ukuran', domain=[('category','=','container')])
    type_id = fields.Many2one('import.reference', string='Tipe', domain=[('category','=','container')])
    display_name = fields.Char(compute='_compute_display_name')
    
    @api.depends('container_no', 'size_id')
    def _compute_display_name(self):
        for rec in self:
            size = rec.size_id.name if rec.size_id else ''
            rec.display_name = f"{rec.container_no} ({size})" if size else rec.container_no