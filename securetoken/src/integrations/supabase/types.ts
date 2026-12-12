export type Json =
  | string
  | number
  | boolean
  | null
  | { [key: string]: Json | undefined }
  | Json[]

export type Database = {
  // Allows to automatically instantiate createClient with right options
  // instead of createClient<Database, { PostgrestVersion: 'XX' }>(URL, KEY)
  __InternalSupabase: {
    PostgrestVersion: "14.18"
  }
  public: {
    Tables: {
      api_keys: {
        Row: {
          created_at: string
          id: string
          key_hash: string
          last_used_at: string | null
          name: string
          org_id: string
          prefix: string
          revoked_at: string | null
          rpm_limit: number | null
          user_id: string
        }
        Insert: {
          created_at?: string
          id?: string
          key_hash: string
          last_used_at?: string | null
          name: string
          org_id: string
          prefix: string
          revoked_at?: string | null
          rpm_limit?: number | null
          user_id: string
        }
        Update: {
          created_at?: string
          id?: string
          key_hash?: string
          last_used_at?: string | null
          name?: string
          org_id?: string
          prefix?: string
          revoked_at?: string | null
          rpm_limit?: number | null
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "api_keys_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      audit_log: {
        Row: {
          actor_user_id: string | null
          api_key_id: string | null
          created_at: string
          detail: Json
          event_type: string
          hash: string | null
          id: number
          org_id: string | null
          prev_hash: string | null
          request_id: string | null
        }
        Insert: {
          actor_user_id?: string | null
          api_key_id?: string | null
          created_at?: string
          detail?: Json
          event_type: string
          hash?: string | null
          id?: number
          org_id?: string | null
          prev_hash?: string | null
          request_id?: string | null
        }
        Update: {
          actor_user_id?: string | null
          api_key_id?: string | null
          created_at?: string
          detail?: Json
          event_type?: string
          hash?: string | null
          id?: number
          org_id?: string | null
          prev_hash?: string | null
          request_id?: string | null
        }
        Relationships: [
          {
            foreignKeyName: "audit_log_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      daily_usage: {
        Row: {
          day: string
          org_id: string
          requests: number
          tokens: number
          user_id: string
        }
        Insert: {
          day: string
          org_id: string
          requests?: number
          tokens?: number
          user_id: string
        }
        Update: {
          day?: string
          org_id?: string
          requests?: number
          tokens?: number
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "daily_usage_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      model_servers: {
        Row: {
          api_key_secret_name: string | null
          base_url: string
          created_at: string
          enabled: boolean
          id: string
          kind: string
          name: string
          org_id: string
          priority: number
        }
        Insert: {
          api_key_secret_name?: string | null
          base_url: string
          created_at?: string
          enabled?: boolean
          id?: string
          kind?: string
          name: string
          org_id: string
          priority?: number
        }
        Update: {
          api_key_secret_name?: string | null
          base_url?: string
          created_at?: string
          enabled?: boolean
          id?: string
          kind?: string
          name?: string
          org_id?: string
          priority?: number
        }
        Relationships: [
          {
            foreignKeyName: "model_servers_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      models: {
        Row: {
          alias: string
          context_window: number
          created_at: string
          enabled: boolean
          id: string
          org_id: string
          server_id: string
          tags: string[]
          upstream_model: string
        }
        Insert: {
          alias: string
          context_window?: number
          created_at?: string
          enabled?: boolean
          id?: string
          org_id: string
          server_id: string
          tags?: string[]
          upstream_model: string
        }
        Update: {
          alias?: string
          context_window?: number
          created_at?: string
          enabled?: boolean
          id?: string
          org_id?: string
          server_id?: string
          tags?: string[]
          upstream_model?: string
        }
        Relationships: [
          {
            foreignKeyName: "models_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "models_server_id_fkey"
            columns: ["server_id"]
            isOneToOne: false
            referencedRelation: "model_servers"
            referencedColumns: ["id"]
          },
        ]
      }
      org_members: {
        Row: {
          created_at: string
          org_id: string
          role: Database["public"]["Enums"]["org_role"]
          user_id: string
        }
        Insert: {
          created_at?: string
          org_id: string
          role?: Database["public"]["Enums"]["org_role"]
          user_id: string
        }
        Update: {
          created_at?: string
          org_id?: string
          role?: Database["public"]["Enums"]["org_role"]
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "org_members_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      organizations: {
        Row: {
          created_at: string
          daily_token_budget: number
          id: string
          name: string
          rpm_limit: number
          user_daily_token_budget: number
          user_rpm_limit: number
        }
        Insert: {
          created_at?: string
          daily_token_budget?: number
          id?: string
          name: string
          rpm_limit?: number
          user_daily_token_budget?: number
          user_rpm_limit?: number
        }
        Update: {
          created_at?: string
          daily_token_budget?: number
          id?: string
          name?: string
          rpm_limit?: number
          user_daily_token_budget?: number
          user_rpm_limit?: number
        }
        Relationships: []
      }
      rate_counters: {
        Row: {
          count: number
          scope: string
          window_start: string
        }
        Insert: {
          count?: number
          scope: string
          window_start: string
        }
        Update: {
          count?: number
          scope?: string
          window_start?: string
        }
        Relationships: []
      }
      requests: {
        Row: {
          api_key_id: string | null
          completed_at: string | null
          created_at: string
          endpoint: string
          error: string | null
          http_status: number | null
          id: string
          input_tokens: number
          latency_ms: number | null
          model_alias: string | null
          org_id: string
          output_tokens: number
          requested_model: string | null
          server_id: string | null
          session_id: string
          status: string
          stream: boolean
          total_tokens: number
          upstream_model: string | null
          usage_estimated: boolean
          user_id: string
        }
        Insert: {
          api_key_id?: string | null
          completed_at?: string | null
          created_at?: string
          endpoint: string
          error?: string | null
          http_status?: number | null
          id?: string
          input_tokens?: number
          latency_ms?: number | null
          model_alias?: string | null
          org_id: string
          output_tokens?: number
          requested_model?: string | null
          server_id?: string | null
          session_id: string
          status?: string
          stream?: boolean
          total_tokens?: number
          upstream_model?: string | null
          usage_estimated?: boolean
          user_id: string
        }
        Update: {
          api_key_id?: string | null
          completed_at?: string | null
          created_at?: string
          endpoint?: string
          error?: string | null
          http_status?: number | null
          id?: string
          input_tokens?: number
          latency_ms?: number | null
          model_alias?: string | null
          org_id?: string
          output_tokens?: number
          requested_model?: string | null
          server_id?: string | null
          session_id?: string
          status?: string
          stream?: boolean
          total_tokens?: number
          upstream_model?: string | null
          usage_estimated?: boolean
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "requests_api_key_id_fkey"
            columns: ["api_key_id"]
            isOneToOne: false
            referencedRelation: "api_keys"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "requests_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "requests_server_id_fkey"
            columns: ["server_id"]
            isOneToOne: false
            referencedRelation: "model_servers"
            referencedColumns: ["id"]
          },
        ]
      }
      response_claims: {
        Row: {
          claimant_id: string
          created_at: string
          decided_at: string | null
          decided_by: string | null
          id: string
          memory_id: string
          reason: string
          status: string
          team_id: string
        }
        Insert: {
          claimant_id: string
          created_at?: string
          decided_at?: string | null
          decided_by?: string | null
          id?: string
          memory_id: string
          reason: string
          status?: string
          team_id: string
        }
        Update: {
          claimant_id?: string
          created_at?: string
          decided_at?: string | null
          decided_by?: string | null
          id?: string
          memory_id?: string
          reason?: string
          status?: string
          team_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "response_claims_memory_id_fkey"
            columns: ["memory_id"]
            isOneToOne: false
            referencedRelation: "response_memory"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "response_claims_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      response_events: {
        Row: {
          created_at: string
          id: number
          kind: string
          llm_called: boolean
          memory_id: string | null
          team_id: string
          user_id: string
        }
        Insert: {
          created_at?: string
          id?: number
          kind: string
          llm_called: boolean
          memory_id?: string | null
          team_id: string
          user_id: string
        }
        Update: {
          created_at?: string
          id?: number
          kind?: string
          llm_called?: boolean
          memory_id?: string | null
          team_id?: string
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "response_events_memory_id_fkey"
            columns: ["memory_id"]
            isOneToOne: false
            referencedRelation: "response_memory"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "response_events_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      response_memory: {
        Row: {
          created_at: string
          created_by: string
          expires_at: string
          failure_confirmed: boolean
          fingerprint: string
          hit_count: number
          id: string
          last_hit_at: string | null
          model_alias: string | null
          project_id: string
          project_version: number
          requirement: string
          response: string
          team_id: string
          tokens: number
          validation_status: string
        }
        Insert: {
          created_at?: string
          created_by: string
          expires_at: string
          failure_confirmed?: boolean
          fingerprint: string
          hit_count?: number
          id?: string
          last_hit_at?: string | null
          model_alias?: string | null
          project_id: string
          project_version: number
          requirement: string
          response: string
          team_id: string
          tokens?: number
          validation_status?: string
        }
        Update: {
          created_at?: string
          created_by?: string
          expires_at?: string
          failure_confirmed?: boolean
          fingerprint?: string
          hit_count?: number
          id?: string
          last_hit_at?: string | null
          model_alias?: string | null
          project_id?: string
          project_version?: number
          requirement?: string
          response?: string
          team_id?: string
          tokens?: number
          validation_status?: string
        }
        Relationships: [
          {
            foreignKeyName: "response_memory_project_id_team_id_fkey"
            columns: ["project_id", "team_id"]
            isOneToOne: false
            referencedRelation: "team_projects"
            referencedColumns: ["id", "team_id"]
          },
          {
            foreignKeyName: "response_memory_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      team_conversation_turns: {
        Row: {
          conversation_id: string
          created_at: string
          created_by: string
          id: string
          memory_id: string | null
          messages: Json
          model_alias: string
          request_id: string
          response: Json
          source: string
          team_id: string
        }
        Insert: {
          conversation_id: string
          created_at?: string
          created_by: string
          id?: string
          memory_id?: string | null
          messages: Json
          model_alias: string
          request_id: string
          response: Json
          source: string
          team_id: string
        }
        Update: {
          conversation_id?: string
          created_at?: string
          created_by?: string
          id?: string
          memory_id?: string | null
          messages?: Json
          model_alias?: string
          request_id?: string
          response?: Json
          source?: string
          team_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "team_conversation_turns_conversation_id_team_id_fkey"
            columns: ["conversation_id", "team_id"]
            isOneToOne: false
            referencedRelation: "team_conversations"
            referencedColumns: ["id", "team_id"]
          },
          {
            foreignKeyName: "team_conversation_turns_memory_id_fkey"
            columns: ["memory_id"]
            isOneToOne: false
            referencedRelation: "response_memory"
            referencedColumns: ["id"]
          },
          {
            foreignKeyName: "team_conversation_turns_request_id_fkey"
            columns: ["request_id"]
            isOneToOne: true
            referencedRelation: "requests"
            referencedColumns: ["id"]
          },
        ]
      }
      team_conversations: {
        Row: {
          created_at: string
          created_by: string
          id: string
          project_id: string
          session_id: string
          team_id: string
          updated_at: string
        }
        Insert: {
          created_at?: string
          created_by: string
          id?: string
          project_id: string
          session_id: string
          team_id: string
          updated_at?: string
        }
        Update: {
          created_at?: string
          created_by?: string
          id?: string
          project_id?: string
          session_id?: string
          team_id?: string
          updated_at?: string
        }
        Relationships: [
          {
            foreignKeyName: "team_conversations_project_id_team_id_fkey"
            columns: ["project_id", "team_id"]
            isOneToOne: false
            referencedRelation: "team_projects"
            referencedColumns: ["id", "team_id"]
          },
          {
            foreignKeyName: "team_conversations_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      team_execution_records: {
        Row: {
          command: string
          conversation_id: string | null
          created_at: string
          created_by: string
          exit_code: number
          id: string
          output: string
          project_id: string
          team_id: string
        }
        Insert: {
          command: string
          conversation_id?: string | null
          created_at?: string
          created_by: string
          exit_code: number
          id?: string
          output?: string
          project_id: string
          team_id: string
        }
        Update: {
          command?: string
          conversation_id?: string | null
          created_at?: string
          created_by?: string
          exit_code?: number
          id?: string
          output?: string
          project_id?: string
          team_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "team_execution_records_conversation_id_team_id_fkey"
            columns: ["conversation_id", "team_id"]
            isOneToOne: false
            referencedRelation: "team_conversations"
            referencedColumns: ["id", "team_id"]
          },
          {
            foreignKeyName: "team_execution_records_project_id_team_id_fkey"
            columns: ["project_id", "team_id"]
            isOneToOne: false
            referencedRelation: "team_projects"
            referencedColumns: ["id", "team_id"]
          },
          {
            foreignKeyName: "team_execution_records_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      team_invitations: {
        Row: {
          accepted_at: string | null
          accepted_by: string | null
          created_at: string
          expires_at: string
          id: string
          invitation_token_hash: string
          invited_by: string
          invited_email: string
          invited_user_id: string | null
          role: Database["public"]["Enums"]["team_role"]
          status: Database["public"]["Enums"]["team_invite_status"]
          team_id: string
        }
        Insert: {
          accepted_at?: string | null
          accepted_by?: string | null
          created_at?: string
          expires_at: string
          id?: string
          invitation_token_hash: string
          invited_by: string
          invited_email: string
          invited_user_id?: string | null
          role: Database["public"]["Enums"]["team_role"]
          status?: Database["public"]["Enums"]["team_invite_status"]
          team_id: string
        }
        Update: {
          accepted_at?: string | null
          accepted_by?: string | null
          created_at?: string
          expires_at?: string
          id?: string
          invitation_token_hash?: string
          invited_by?: string
          invited_email?: string
          invited_user_id?: string | null
          role?: Database["public"]["Enums"]["team_role"]
          status?: Database["public"]["Enums"]["team_invite_status"]
          team_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "team_invitations_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      team_members: {
        Row: {
          display_name: string | null
          email: string
          id: string
          joined_at: string
          role: Database["public"]["Enums"]["team_role"]
          status: Database["public"]["Enums"]["team_member_status"]
          team_id: string
          updated_at: string
          user_id: string
        }
        Insert: {
          display_name?: string | null
          email: string
          id?: string
          joined_at?: string
          role?: Database["public"]["Enums"]["team_role"]
          status?: Database["public"]["Enums"]["team_member_status"]
          team_id: string
          updated_at?: string
          user_id: string
        }
        Update: {
          display_name?: string | null
          email?: string
          id?: string
          joined_at?: string
          role?: Database["public"]["Enums"]["team_role"]
          status?: Database["public"]["Enums"]["team_member_status"]
          team_id?: string
          updated_at?: string
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "team_members_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      team_projects: {
        Row: {
          created_at: string
          created_by: string
          description: string | null
          id: string
          name: string
          team_id: string
          version: number
        }
        Insert: {
          created_at?: string
          created_by: string
          description?: string | null
          id?: string
          name: string
          team_id: string
          version?: number
        }
        Update: {
          created_at?: string
          created_by?: string
          description?: string | null
          id?: string
          name?: string
          team_id?: string
          version?: number
        }
        Relationships: [
          {
            foreignKeyName: "team_projects_team_id_fkey"
            columns: ["team_id"]
            isOneToOne: false
            referencedRelation: "teams"
            referencedColumns: ["id"]
          },
        ]
      }
      teams: {
        Row: {
          created_at: string
          description: string | null
          id: string
          name: string
          org_id: string
          owner_id: string
          updated_at: string
        }
        Insert: {
          created_at?: string
          description?: string | null
          id?: string
          name: string
          org_id: string
          owner_id: string
          updated_at?: string
        }
        Update: {
          created_at?: string
          description?: string | null
          id?: string
          name?: string
          org_id?: string
          owner_id?: string
          updated_at?: string
        }
        Relationships: [
          {
            foreignKeyName: "teams_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
      wallets: {
        Row: {
          balance: number
          org_id: string
          updated_at: string
          user_id: string
        }
        Insert: {
          balance?: number
          org_id: string
          updated_at?: string
          user_id: string
        }
        Update: {
          balance?: number
          org_id?: string
          updated_at?: string
          user_id?: string
        }
        Relationships: [
          {
            foreignKeyName: "wallets_org_id_fkey"
            columns: ["org_id"]
            isOneToOne: false
            referencedRelation: "organizations"
            referencedColumns: ["id"]
          },
        ]
      }
    }
    Views: {
      [_ in never]: never
    }
    Functions: {
      _accept_invite: {
        Args: { _inv: Database["public"]["Tables"]["team_invitations"]["Row"] }
        Returns: string
      }
      accept_team_invitation: { Args: { _token: string }; Returns: string }
      accept_team_invitation_by_id: { Args: { _id: string }; Returns: string }
      bump_project_version: { Args: { _project: string }; Returns: number }
      change_team_member_role: {
        Args: {
          _member: string
          _role: Database["public"]["Enums"]["team_role"]
        }
        Returns: undefined
      }
      create_team: {
        Args: { _description: string; _name: string }
        Returns: string
      }
      create_team_invitation: {
        Args: {
          _email: string
          _role: Database["public"]["Enums"]["team_role"]
          _team: string
        }
        Returns: Json
      }
      create_team_project: {
        Args: { _description: string; _name: string; _team: string }
        Returns: string
      }
      decide_response_claim: {
        Args: { _claim: string; _confirm: boolean }
        Returns: undefined
      }
      delete_team: { Args: { _team: string }; Returns: undefined }
      ensure_workspace: { Args: never; Returns: string }
      finalize_request: {
        Args: {
          _error: string
          _est: boolean
          _http: number
          _id: string
          _in: number
          _latency: number
          _out: number
          _status: string
        }
        Returns: undefined
      }
      gateway_save_execution: {
        Args: {
          _command: string
          _conversation: string
          _exit: number
          _key: string
          _output: string
          _project: string
          _team: string
        }
        Returns: string
      }
      gateway_team_memory: {
        Args: {
          _action: string
          _key: string
          _payload: Json
          _project: string
          _team: string
        }
        Returns: Json
      }
      hit_rate: { Args: { _limit: number; _scope: string }; Returns: number }
      is_org_admin: { Args: { _org: string; _uid: string }; Returns: boolean }
      is_org_member: { Args: { _org: string; _uid: string }; Returns: boolean }
      leave_team: { Args: { _team: string }; Returns: undefined }
      memory_lookup: {
        Args: { _fingerprint: string; _project: string; _team: string }
        Returns: Json
      }
      memory_store: {
        Args: {
          _fingerprint: string
          _model: string
          _project: string
          _requirement: string
          _response: string
          _team: string
          _tokens: number
          _ttl_hours: number
          _version: number
        }
        Returns: string
      }
      my_team_role: {
        Args: { _team: string }
        Returns: Database["public"]["Enums"]["team_role"]
      }
      remove_team_member: { Args: { _member: string }; Returns: undefined }
      revoke_team_invitation: { Args: { _id: string }; Returns: undefined }
      save_team_execution: {
        Args: {
          _command: string
          _conversation: string
          _exit: number
          _output: string
          _project: string
          _team: string
        }
        Returns: string
      }
      submit_response_claim: {
        Args: { _memory: string; _reason: string }
        Returns: string
      }
      team_rank: {
        Args: { _r: Database["public"]["Enums"]["team_role"] }
        Returns: number
      }
      team_role_of: {
        Args: { _team: string; _uid: string }
        Returns: Database["public"]["Enums"]["team_role"]
      }
      transfer_team_ownership: {
        Args: { _member: string; _team: string }
        Returns: undefined
      }
      update_team: {
        Args: { _description: string; _name: string; _team: string }
        Returns: undefined
      }
      verify_audit_chain: {
        Args: never
        Returns: {
          checked: number
          first_broken_id: number
        }[]
      }
    }
    Enums: {
      org_role: "owner" | "admin" | "member"
      team_invite_status: "pending" | "accepted" | "expired" | "revoked"
      team_member_status: "active" | "removed" | "left"
      team_role: "owner" | "admin" | "member" | "viewer"
    }
    CompositeTypes: {
      [_ in never]: never
    }
  }
}

type DatabaseWithoutInternals = Omit<Database, "__InternalSupabase">

type DefaultSchema = DatabaseWithoutInternals[Extract<keyof Database, "public">]

export type Tables<
  DefaultSchemaTableNameOrOptions extends
    | keyof (DefaultSchema["Tables"] & DefaultSchema["Views"])
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
        DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
      DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])[TableName] extends {
      Row: infer R
    }
    ? R
    : never
  : DefaultSchemaTableNameOrOptions extends keyof (DefaultSchema["Tables"] &
        DefaultSchema["Views"])
    ? (DefaultSchema["Tables"] &
        DefaultSchema["Views"])[DefaultSchemaTableNameOrOptions] extends {
        Row: infer R
      }
      ? R
      : never
    : never

export type TablesInsert<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Insert: infer I
    }
    ? I
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
    ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
        Insert: infer I
      }
      ? I
      : never
    : never

export type TablesUpdate<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends (DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never) = never,
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Update: infer U
    }
    ? U
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
    ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
        Update: infer U
      }
      ? U
      : never
    : never

export type Enums<
  DefaultSchemaEnumNameOrOptions extends
    | keyof DefaultSchema["Enums"]
    | { schema: keyof DatabaseWithoutInternals },
  EnumName extends (DefaultSchemaEnumNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"]
    : never) = never,
> = DefaultSchemaEnumNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"][EnumName]
  : DefaultSchemaEnumNameOrOptions extends keyof DefaultSchema["Enums"]
    ? DefaultSchema["Enums"][DefaultSchemaEnumNameOrOptions]
    : never

export type CompositeTypes<
  PublicCompositeTypeNameOrOptions extends
    | keyof DefaultSchema["CompositeTypes"]
    | { schema: keyof DatabaseWithoutInternals },
  CompositeTypeName extends (PublicCompositeTypeNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals
  }
    ? keyof DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"]
    : never) = never,
> = PublicCompositeTypeNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals
}
  ? DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"][CompositeTypeName]
  : PublicCompositeTypeNameOrOptions extends keyof DefaultSchema["CompositeTypes"]
    ? DefaultSchema["CompositeTypes"][PublicCompositeTypeNameOrOptions]
    : never

export const Constants = {
  public: {
    Enums: {
      org_role: ["owner", "admin", "member"],
      team_invite_status: ["pending", "accepted", "expired", "revoked"],
      team_member_status: ["active", "removed", "left"],
      team_role: ["owner", "admin", "member", "viewer"],
    },
  },
} as const
